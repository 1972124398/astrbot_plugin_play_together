"""Tests for 猜珠 (mastermind): feedback, safe payloads, hints, best records,
public-view redaction, corrupt-state tolerance, party rules and frontend wiring.

Run from the repository root:
    python -m unittest tests.test_mastermind -v
"""

import copy
import json
import random
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import astrbot_plugin_play_together.mastermind as mm  # noqa: E402
from astrbot_plugin_play_together.framework import (  # noqa: E402
    committed_scene,
    finished_room,
    public_room,
)
from astrbot_plugin_play_together.game_api import Game, PUZZLE_GAMES  # noqa: E402
from astrbot_plugin_play_together.games import GAMES, game_terms  # noqa: E402
from astrbot_plugin_play_together.mastermind import (  # noqa: E402
    ALL_SECRETS,
    COLOR_COUNT,
    COLOR_NAMES,
    COLOR_SYMBOLS,
    FALLBACK_SECRETS,
    MASTERMIND_KEYS,
    MAX_BEST_ATTEMPTS,
    MAX_GUESSES,
    MAX_HINTS,
    MAX_PAYLOAD_LENGTH,
    MIN_BEST_ATTEMPTS,
    OUTCOMES,
    PALETTE,
    RULES,
    SLOTS,
    STATUS_LOST,
    STATUS_PLAYING,
    STATUS_STOPPED,
    STATUS_WON,
    MastermindGame,
    MastermindInputError,
    as_code,
    code_text,
    evaluate_guess,
    extract_payload,
    feedback,
    parse_colors,
    score_guess,
)
from astrbot_plugin_play_together.state import (  # noqa: E402
    BEST_FIELDS,
    RECORD_OUTCOMES,
    PlayState,
    Room,
)

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "web"
JS_PATH = WEB / "games" / "mastermind.js"
CSS_PATH = WEB / "games-mastermind.css"

# Public key sets: the allowlist is deliberately exact so a careless extra
# field (above all a hidden colour or answer) is caught immediately.
BASE_KEYS = {
    "slots", "colors", "max_guesses", "max_hints", "guesses", "attempts",
    "attempts_left", "status", "finished", "outcome", "next", "revealed",
    "hints_used", "hints_left", "hint_available", "best_attempts",
    "new_best_attempts", "last_event", "rules",
}
FINISHED_KEYS = BASE_KEYS | {"answer"}
GUESS_KEYS = {"colors", "exact", "misplaced"}
FORBIDDEN_KEYS = {"answer", "secret", "solution", "code", "_answer", "winning_guess"}


class FixedRng:
    """Returns one scripted secret and records every candidate collection."""

    def __init__(self, pick):
        self.pick = pick
        self.calls = []

    def choice(self, seq):
        seq = list(seq)
        self.calls.append(seq)
        if self.pick not in seq:
            raise AssertionError(f"{self.pick!r} was not offered ({len(seq)} candidates)")
        return self.pick


class NoRng:
    """Raises if anything tries to consume RNG for a non-random operation."""

    def choice(self, seq):
        raise AssertionError("rng.choice must not be used here")

    def randint(self, low, high):
        raise AssertionError("rng.randint must not be used here")


class NoChoiceRng:
    """Only supports randint; exercises the bounded fallback draw."""

    def __init__(self, values):
        self.values = list(values)

    def choice(self, seq):
        raise TypeError("choice is not available")

    def randint(self, low, high):
        value = self.values.pop(0)
        if not low <= value <= high:
            raise AssertionError("scripted value out of range")
        return value


class BrokenRng:
    """Every draw fails; start must still produce a valid secret."""

    def choice(self, seq):
        raise RuntimeError("broken")

    def randint(self, low, high):
        raise RuntimeError("broken")


class EmptyPoolRng:
    """Offers an empty or malformed pool, then fails randint as well."""

    def __init__(self, value):
        self.value = value

    def choice(self, seq):
        return self.value

    def randint(self, low, high):
        raise RuntimeError("no randint")


GAME = MastermindGame()


def new_data(answer=(0, 1, 2, 3), best=None, status=STATUS_PLAYING, outcome=""):
    """A pristine state dictionary shaped exactly like ``game.start``."""
    data = {
        "answer": list(answer),
        "guesses": [],
        "revealed": [],
        "hints_used": 0,
        "status": status,
        "outcome": outcome,
        "best_attempts": best,
        "new_best_attempts": False,
        "seq": 1,
        "last_event": {"seq": 1, "type": "start"},
    }
    return data


def registry():
    """Local registry so framework projections work before root registration."""
    table = dict(GAMES)
    table.setdefault("mastermind", GAME)
    return table


def submit(game, data, colors, rng=None):
    return game.advance(data, {"action": "submit", "colors": list(colors)}, rng or NoRng())


def wrong_codes(answer, count):
    """The first ``count`` complete rows that differ from ``answer``."""
    answer = list(answer)
    codes = []
    for code in ALL_SECRETS:
        if list(code) == answer:
            continue
        codes.append(list(code))
        if len(codes) >= count:
            return codes
    raise AssertionError("not enough wrong codes")


def play_wrong(game, data, count, start=0):
    for code in wrong_codes(data["answer"], start + count)[start:]:
        turn = submit(game, data, code)
        if not turn.finished:
            assert turn.outcome == ""
    return data


def play_win(game, data):
    """Solve ``data`` immediately by submitting its answer."""
    return submit(game, data, data["answer"])


def win_in(game, attempts, answer=(0, 1, 2, 3), best=None, hints=0, rng=None):
    """Build a state that wins on exactly ``attempts`` guesses.

    Wrong guesses are deterministic complete rows that differ from ``answer``.
    ``hints`` hints are requested first when non-zero.
    """
    data = new_data(answer, best=best)
    for _ in range(hints):
        game.hint(data)
    codes = wrong_codes(answer, attempts - 1) if attempts > 1 else []
    for code in codes:
        turn = submit(game, data, code)
        assert not turn.finished
    turn = submit(game, data, answer)
    assert turn.finished and turn.outcome == "puzzle_win", turn.facts
    return data


def make_room(data, mode="solo", outcome="", phase="playing", last_public="猜珠开局"):
    seats = []
    player_id = "p1"
    if mode == "party":
        seats = [
            {"seat": 0, "player_id": "p0", "name": "阿青"},
            {"seat": 1, "player_id": "p1", "name": "小满"},
            {"seat": 2, "player_id": "p2", "name": "知秋"},
            {"seat": 3, "player_id": "p3", "name": "听雨"},
        ]
        player_id = "p0"
    return Room(
        scope="scope", origin="origin", game="mastermind", phase=phase,
        updated=100.0, expires=200.0, player_id=player_id,
        player_name="阿青" if mode == "party" else "朋友", data=data, revision=3,
        last_public=last_public, messages=[], outcome=outcome, mode=mode,
        seats=seats, ticket="mock-ticket" if mode == "party" else "",
    )


def collect_keys(value, found=None):
    """Recursively collect every mapping key in a JSON-like value."""
    if found is None:
        found = set()
    if isinstance(value, dict):
        for key, item in value.items():
            found.add(key)
            collect_keys(item, found)
    elif isinstance(value, (list, tuple)):
        for item in value:
            collect_keys(item, found)
    return found


def reference_feedback(answer, guess):
    """Independent two-pass reference: remove exact matches first, then pair."""
    answer = list(answer)
    guess = list(guess)
    exact = 0
    left_answer = []
    left_guess = []
    for expected, actual in zip(answer, guess):
        if expected == actual:
            exact += 1
        else:
            left_answer.append(expected)
            left_guess.append(actual)
    misplaced = 0
    for color in set(left_guess):
        misplaced += min(left_guess.count(color), left_answer.count(color))
    return exact, misplaced


# =========================================================================== #
class MetadataTests(unittest.TestCase):
    """Contract metadata: keys, names, aliases, icon, scripts and texts."""

    def test_module_key_and_class_contract(self):
        self.assertEqual(MASTERMIND_KEYS, ("mastermind",))
        self.assertIsInstance(GAME, Game)
        self.assertEqual(type(GAME).__name__, "MastermindGame")
        self.assertEqual(GAME.name, "猜珠")
        self.assertEqual(GAME.short_name, "猜珠")
        self.assertEqual(GAME.icon, "珠")
        self.assertIs(GAME.category, PUZZLE_GAMES)
        self.assertEqual(GAME.category.key, "puzzle")
        self.assertEqual(GAME.duration, "2–5 分钟")
        self.assertEqual(GAME.web_script, "games/mastermind.js")
        self.assertEqual(MASTERMIND_KEYS[0], "mastermind")

    def test_description_is_a_short_card_sentence(self):
        self.assertIsInstance(GAME.description, str)
        self.assertLessEqual(len(GAME.description), 28)
        self.assertGreaterEqual(len(GAME.description), 10)
        self.assertIn("彩珠", GAME.description)
        self.assertRegex(GAME.description, r"[\u4e00-\u9fff]")
        self.assertTrue(GAME.description.endswith("。"))
        self.assertEqual(GAME.description.count("。"), 1)

    def test_aliases_cover_the_required_vocabulary(self):
        aliases = set(GAME.aliases)
        for term in ("mastermind", "猜珠", "珠玑", "密码破译", "猜颜色", "彩珠密码", "珠链密码"):
            self.assertIn(term, aliases)
        self.assertIn(GAME.name, aliases)
        self.assertEqual(len(aliases), len(GAME.aliases), "aliases should not repeat")

    def test_aliases_and_icon_do_not_collide_with_existing_games(self):
        terms = game_terms("mastermind", GAME)
        for key, handler in GAMES.items():
            if key == "mastermind":
                continue  # after the lead registers the game it is this very handler
            existing = game_terms(key, handler)
            self.assertFalse(terms & existing, f"term collision with {key}: {terms & existing}")
            self.assertNotEqual(handler.icon, GAME.icon, f"icon collision with {key}")
        self.assertNotEqual(GAME.icon, Game.icon)
        # Terms are case-folded so "Mastermind" resolves just like "mastermind".
        self.assertIn("mastermind", terms)
        self.assertEqual("Mastermind".strip().casefold() in terms, True)

    def test_quick_messages_are_complete_chinese_prompts(self):
        self.assertGreaterEqual(len(GAME.quick_messages), 4)
        for label, prompt in GAME.quick_messages:
            self.assertIsInstance(label, str)
            self.assertIsInstance(prompt, str)
            self.assertTrue(label.strip())
            self.assertGreaterEqual(len(prompt), 12)
            self.assertRegex(prompt, r"[\u4e00-\u9fff]")

    def test_controls_ai_and_registration_shape(self):
        controls = GAME.controls(new_data())
        self.assertEqual(controls, {"type": "custom", "again_label": "再来一局",
                                    "concede_label": "结束本局"})
        self.assertIsNone(GAME.ai_delay(new_data()))
        # Every key/alias must be a non-empty string usable in URLs and messages.
        for term in (MASTERMIND_KEYS[0], *GAME.aliases):
            self.assertIsInstance(term, str)
            self.assertEqual(term.strip(), term)
            self.assertTrue(term)

    def test_palette_has_six_distinct_named_and_symbolised_colours(self):
        self.assertEqual(len(PALETTE), COLOR_COUNT)
        self.assertEqual([item["id"] for item in PALETTE], list(range(6)))
        self.assertEqual(len(set(COLOR_NAMES)), 6)
        self.assertEqual(len(set(COLOR_SYMBOLS)), 6)
        self.assertTrue(all(name and symbol for name, symbol in zip(COLOR_NAMES, COLOR_SYMBOLS)))
        for item in PALETTE:
            self.assertEqual(set(item), {"id", "name", "symbol"})

    def test_exposes_expected_constants(self):
        self.assertEqual((SLOTS, COLOR_COUNT, MAX_GUESSES, MAX_HINTS), (4, 6, 8, 2))
        self.assertEqual((MIN_BEST_ATTEMPTS, MAX_BEST_ATTEMPTS), (1, 8))
        self.assertEqual(OUTCOMES, ("puzzle_win", "puzzle_over", "stopped"))
        self.assertEqual(len(ALL_SECRETS), 6 ** 4)
        self.assertEqual(len(set(ALL_SECRETS)), 6 ** 4)
        self.assertEqual(set(RULES), {"slots", "colors", "max_guesses", "max_hints",
                                      "palette", "feedback", "summary"})


# =========================================================================== #
class FeedbackTests(unittest.TestCase):
    """The black/white algorithm, with special attention to duplicate colours."""

    def test_all_exact_is_four_black(self):
        self.assertEqual(evaluate_guess((0, 1, 2, 3), (0, 1, 2, 3)), (4, 0))
        self.assertEqual(evaluate_guess((5, 5, 5, 5), (5, 5, 5, 5)), (4, 0))
        self.assertEqual(feedback([0, 1, 2, 3], [0, 1, 2, 3]), {"exact": 4, "misplaced": 0})

    def test_no_colour_shared_is_all_white_empty(self):
        self.assertEqual(evaluate_guess((0, 1, 2, 3), (4, 4, 4, 4)), (0, 0))
        self.assertEqual(evaluate_guess((0, 0, 0, 0), (1, 2, 3, 4)), (0, 0))
        self.assertEqual(evaluate_guess((1, 2, 3, 4), (5, 5, 5, 5)), (0, 0))

    def test_swapped_pairs_are_all_misplaced(self):
        self.assertEqual(evaluate_guess((0, 1, 2, 3), (3, 2, 1, 0)), (0, 4))
        self.assertEqual(evaluate_guess((0, 0, 1, 1), (1, 1, 0, 0)), (0, 4))
        self.assertEqual(evaluate_guess((0, 1, 0, 1), (1, 0, 1, 0)), (0, 4))
        self.assertEqual(evaluate_guess((0, 1, 2, 3), (1, 0, 3, 2)), (0, 4))

    def test_exact_and_misplaced_mix(self):
        self.assertEqual(evaluate_guess((0, 1, 2, 3), (0, 2, 1, 4)), (1, 2))
        self.assertEqual(evaluate_guess((0, 1, 2, 3), (5, 1, 0, 4)), (1, 1))
        self.assertEqual(evaluate_guess((0, 1, 2, 3), (0, 1, 4, 5)), (2, 0))
        self.assertEqual(evaluate_guess((0, 1, 2, 3), (2, 3, 0, 1)), (0, 4))

    def test_duplicate_colours_are_counted_by_minimum_occurrences(self):
        # Answer has two 0s and two 1s; guess reuses 0 three times.  Only the
        # two 0s that exist in the answer may be matched (both are exact here).
        self.assertEqual(evaluate_guess((0, 0, 1, 1), (0, 0, 0, 2)), (2, 0))
        # Two exact 1s + swapped 0s: the 1s at 2 and 3 match, swapped 0s pair.
        self.assertEqual(evaluate_guess((0, 0, 1, 1), (0, 1, 1, 0)), (2, 2))
        # Answer has one 1; guess has three 1s -> only one can count at all.
        self.assertEqual(evaluate_guess((0, 1, 2, 3), (1, 1, 1, 4)), (1, 0))
        self.assertEqual(evaluate_guess((0, 1, 2, 3), (4, 1, 1, 1)), (1, 0))
        # Two 1s in the answer, three guessed: 2 total matches, minus exact.
        self.assertEqual(evaluate_guess((1, 1, 2, 3), (1, 2, 1, 1)), (1, 2))
        # Answer's 2s and guessed 2s: no exact, two misplaced, extra ignored.
        self.assertEqual(evaluate_guess((2, 2, 4, 4), (4, 4, 2, 2)), (0, 4))
        self.assertEqual(evaluate_guess((2, 2, 4, 4), (2, 4, 4, 4)), (3, 0))
        self.assertEqual(evaluate_guess((2, 2, 4, 4), (4, 2, 4, 2)), (2, 2))

    def test_extra_duplicate_never_creates_feedback_past_four(self):
        answer = (3, 3, 3, 3)
        for guess in ALL_SECRETS[::79]:
            exact, misplaced = evaluate_guess(answer, guess)
            self.assertLessEqual(exact + misplaced, 4)
            self.assertGreaterEqual(misplaced, 0)
            if guess.count(3) == 0:
                self.assertEqual((exact, misplaced), (0, 0))
            elif guess.count(3) == 4:
                self.assertEqual((exact, misplaced), (4, 0))

    def test_two_pass_reference_agrees_with_backend(self):
        probes = list(ALL_SECRETS[::113])
        probes += [
            (0, 0, 0, 0), (1, 1, 1, 1), (0, 0, 1, 1), (1, 1, 0, 0),
            (0, 1, 1, 0), (0, 2, 1, 4), (5, 5, 4, 4), (2, 2, 0, 0),
        ]
        for answer in ALL_SECRETS:
            for guess in probes:
                self.assertEqual(evaluate_guess(answer, guess),
                                 reference_feedback(answer, guess),
                                 f"answer={answer} guess={guess}")
        # A deterministic sample of all-pairs, including repeated colours.
        sample = list(ALL_SECRETS[::47])
        for answer in sample:
            for guess in sample:
                self.assertEqual(evaluate_guess(answer, guess),
                                 reference_feedback(answer, guess))

    def test_feedback_is_symmetric_in_total_matches(self):
        for answer in ALL_SECRETS[::131]:
            for guess in ALL_SECRETS[::173]:
                a_exact, a_misplaced = evaluate_guess(answer, guess)
                b_exact, b_misplaced = evaluate_guess(guess, answer)
                self.assertEqual(a_exact, b_exact)
                self.assertEqual(a_exact + a_misplaced, b_exact + b_misplaced)

    def test_inputs_are_not_mutated_and_lists_or_tuples_both_work(self):
        answer = [0, 1, 2, 3]
        guess = (0, 2, 1, 4)
        snapshot = (copy.deepcopy(answer), tuple(guess))
        self.assertEqual(evaluate_guess(answer, guess), (1, 2))
        self.assertEqual((answer, guess), snapshot)
        self.assertEqual(feedback(answer, guess), {"exact": 1, "misplaced": 2})
        self.assertIs(score_guess, evaluate_guess)

    def test_invalid_rows_raise_value_error(self):
        for bad in (None, [], [0, 1, 2], [0, 1, 2, 3, 4], [0, 1, 2, 6],
                    [0, 1, 2, -1], [True, 1, 2, 3], [0, 1, 2, 3.0], "0123",
                    [0, 1, 2, "3"], {"a": 1}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    evaluate_guess((0, 1, 2, 3), bad)
                with self.assertRaises(ValueError):
                    evaluate_guess(bad, (0, 1, 2, 3))


# =========================================================================== #
class PayloadValidationTests(unittest.TestCase):
    """Untrusted payload handling: explicit Chinese rejects and zero writes."""

    def test_parse_colors_accepts_only_real_int_lists(self):
        self.assertEqual(parse_colors([0, 1, 2, 3]), (0, 1, 2, 3))
        self.assertEqual(parse_colors((5, 5, 0, 0)), (5, 5, 0, 0))
        self.assertEqual(parse_colors([0, 0, 0, 0]), (0, 0, 0, 0))

    def test_parse_colors_rejects_bad_shapes_types_and_ranges(self):
        cases = {
            "none": None, "int": 3, "string": "0123", "bytes": b"0123",
            "dict": {"0": 0, "1": 1}, "empty": [], "short": [0, 1, 2],
            "long": [0, 1, 2, 3, 4], "nested": [[0], 1, 2, 3],
            "bool-true": [True, 1, 2, 3], "bool-false": [0, False, 2, 3],
            "float": [2.0, 1, 2, 3], "nan": [float("nan"), 1, 2, 3],
            "string-digit": ["2", 0, 1, 2], "negative": [-1, 0, 1, 2],
            "six": [6, 0, 1, 2], "huge": [10 ** 80, 0, 1, 2],
            "none-item": [0, None, 1, 2], "dict-item": [0, {}, 1, 2],
            "set": {0, 1, 2, 3},
        }
        for name, value in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(MastermindInputError) as caught:
                    parse_colors(value)
                message = caught.exception.message
                self.assertIsInstance(message, str)
                self.assertRegex(message, r"[\u4e00-\u9fff]")
                self.assertIn("不计次数", message)

    def test_extract_payload_accepts_dict_and_json_string(self):
        payload = {"action": "submit", "colors": [0, 1, 2, 3]}
        self.assertIs(extract_payload(payload), payload)
        self.assertEqual(extract_payload(' {"action": "submit", "colors": [0, 1, 2, 3]} '), payload)
        self.assertEqual(extract_payload('{"action":"hint"}'), {"action": "hint"})

    def test_extract_payload_rejects_structural_junk(self):
        cases = ["", "  ", "hello", "0,1,2,3", "{", '{"action":', "[0,1,2,3]",
                 "null", "true", "42", '"text"', "{" + "a" * (MAX_PAYLOAD_LENGTH + 5)]
        for raw in cases:
            with self.subTest(raw=raw[:30]):
                with self.assertRaises(MastermindInputError) as caught:
                    extract_payload(raw)
                self.assertRegex(caught.exception.message, r"[\u4e00-\u9fff]")
                self.assertTrue(caught.exception.message)
        for value in (None, 3, [], [0, 1, 2, 3], b"{}", object()):
            with self.subTest(type=type(value).__name__):
                with self.assertRaises(MastermindInputError):
                    extract_payload(value)

    def test_extract_payload_survives_deeply_nested_json(self):
        for raw in ("[" * 200 + "]" * 200, "{" * 200 + "}" * 200):
            try:
                extract_payload(raw)
            except MastermindInputError:
                pass
            except RecursionError:  # pragma: no cover - must never escape
                self.fail("RecursionError escaped extract_payload")
            else:  # pragma: no cover - a valid dict here would still be junk
                self.fail("nested junk was accepted")
        # A deeply nested colours value is structurally a JSON object, but the
        # colours themselves are rejected by the colour validator.
        payload = extract_payload('{"action":"submit","colors":' + "[" * 120 + "0" + "]" * 120 + "}")
        with self.assertRaises(MastermindInputError):
            parse_colors(payload.get("colors"))

    def test_advance_rejects_every_bad_payload_without_mutating_state(self):
        game = MastermindGame()
        base = new_data((0, 1, 2, 3))
        bad_payloads = [
            None, 3, [], [0, 1, 2, 3], "", "   ", "hello", "0 1 2 3", "{",
            '{"action":"submit"}', '{"action":"submit","colors":null}',
            '{"action":"submit","colors":"0123"}',
            '{"action":"submit","colors":[0,1,2]}',
            '{"action":"submit","colors":[0,1,2,3,4]}',
            '{"action":"submit","colors":[0,1,2,6]}',
            '{"action":"submit","colors":[0,1,2,-1]}',
            '{"action":"submit","colors":[2.0,1,2,3]}',
            '{"action":"submit","colors":[true,1,2,3]}',
            '{"action":"submit","colors":[false,1,2,3]}',
            '{"action":"submit","colors":["2",1,2,3]}',
            '{"action":"submit","colors":[0,1,2,[3]]}',
            '{"action":"submit","colors":[0,1,2,{}]}',
            '{"action":"submit","colors":[NaN,1,2,3]}',
            '{"action":"submit","colors":[Infinity,1,2,3]}',
            '{"colors":[0,1,2,3]}', '{"action":null,"colors":[0,1,2,3]}',
            '{"action":"fly","colors":[0,1,2,3]}', '{"action":5}',
            '{"action":""}', '{"action":"submit ","colors":[0,1,2]}',
            "[0,1,2,3]", "null", "42", "x" * (MAX_PAYLOAD_LENGTH + 1),
            '{"action":"submit","colors":[0,1,2,3],"pad":"' + "x" * 600 + '"}',
            {"action": "submit"}, {"action": "submit", "colors": []},
            {"action": "submit", "colors": [0, 1, 2, True]},
            {"action": "fly"}, {}, {"colors": [0, 1, 2, 3]},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=str(payload)[:48]):
                data = copy.deepcopy(base)
                before = copy.deepcopy(data)
                turn = game.advance(data, payload, NoRng())
                self.assertIsInstance(turn.facts, str)
                self.assertRegex(turn.facts, r"[\u4e00-\u9fff]")
                self.assertFalse(turn.finished)
                self.assertEqual(turn.outcome, "")
                self.assertEqual(data, before, "invalid input must not touch state")
                self.assertEqual(game.public(data)["guesses"], [])
                self.assertEqual(game.public(data)["attempts"], 0)
        # Still pristine: the next valid guess is attempt 1.
        data = copy.deepcopy(base)
        turn = submit(game, data, (0, 0, 0, 0))
        self.assertFalse(turn.finished)
        self.assertEqual(data["guesses"][0]["colors"], [0, 0, 0, 0])
        self.assertEqual(game.public(data)["attempts"], 1)

    def test_valid_dict_and_json_string_behave_identically(self):
        a = new_data((2, 5, 0, 3))
        b = new_data((2, 5, 0, 3))
        turn_a = GAME.advance(a, {"action": "submit", "colors": [0, 1, 2, 3]}, NoRng())
        turn_b = GAME.advance(b, '{"action": "submit", "colors": [0, 1, 2, 3]}', NoRng())
        self.assertEqual(turn_a.facts, turn_b.facts)
        self.assertEqual(a, b)
        self.assertEqual(a["guesses"], [{"colors": [0, 1, 2, 3], "exact": 1, "misplaced": 2}])

    def test_action_is_trimmed_and_case_insensitive(self):
        data = new_data((0, 1, 2, 3))
        turn = GAME.advance(data, '{"action":"  SuBmIt  ","colors":[0,0,0,0]}', NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual(len(data["guesses"]), 1)
        data = new_data((0, 1, 2, 3))
        turn = GAME.advance(data, '{"action":" HINT "}', NoRng())
        self.assertEqual(data["revealed"], [{"index": 0, "color": 0}])
        self.assertFalse(turn.finished)


# =========================================================================== #
class DealAndRestartTests(unittest.TestCase):
    """Secret generation, restart sanitisation and best-record carry-over."""

    def test_start_shapes_a_pristine_playing_round(self):
        data = GAME.start({}, random.Random(11))
        self.assertEqual(set(data), {"answer", "guesses", "revealed", "hints_used",
                                     "status", "outcome", "best_attempts",
                                     "new_best_attempts", "seq", "last_event"})
        self.assertEqual(as_code(data["answer"]), tuple(data["answer"]))
        self.assertEqual(len(data["answer"]), SLOTS)
        self.assertEqual(data["guesses"], [])
        self.assertEqual(data["revealed"], [])
        self.assertEqual(data["hints_used"], 0)
        self.assertEqual(data["status"], STATUS_PLAYING)
        self.assertEqual(data["outcome"], "")
        self.assertIsNone(data["best_attempts"])
        self.assertIs(data["new_best_attempts"], False)
        self.assertEqual(data["seq"], 1)
        self.assertEqual(data["last_event"], {"seq": 1, "type": "start"})
        view = GAME.public(data)
        self.assertEqual(set(view), BASE_KEYS)
        self.assertEqual(view["attempts"], 0)
        self.assertEqual(view["attempts_left"], MAX_GUESSES)
        self.assertEqual(view["hints_used"], 0)
        self.assertEqual(view["hints_left"], MAX_HINTS)
        self.assertTrue(view["hint_available"])
        self.assertEqual(view["last_event"], {"seq": 1, "type": "start"})
        self.assertNotIn("answer", view)

    def test_start_clears_any_previous_best_or_state(self):
        data = GAME.start({}, random.Random(3))
        play_win(GAME, data)
        # A brand-new start() never reads a previous view.
        fresh = GAME.start({}, random.Random(4))
        self.assertEqual(fresh["guesses"], [])
        self.assertIsNone(fresh["best_attempts"])
        self.assertEqual(fresh["hints_used"], 0)
        self.assertEqual(fresh["revealed"], [])

    def test_secret_draw_uses_rng_choice_over_all_codes(self):
        rng = FixedRng((4, 2, 0, 5))
        data = GAME.start({}, rng)
        self.assertEqual(data["answer"], [4, 2, 0, 5])
        self.assertEqual(len(rng.calls), 1)
        self.assertEqual(len(rng.calls[0]), len(ALL_SECRETS))
        self.assertEqual(set(rng.calls[0]), set(ALL_SECRETS))
        self.assertIn((0, 0, 0, 0), rng.calls[0])
        self.assertIn((5, 5, 5, 5), rng.calls[0])

    def test_secret_can_repeat_colours_and_every_code_is_reachable(self):
        for pick in ((0, 0, 0, 0), (5, 5, 5, 5), (1, 1, 4, 4), (3, 0, 3, 0)):
            with self.subTest(pick=pick):
                data = GAME.start({}, FixedRng(pick))
                self.assertEqual(data["answer"], list(pick))
        self.assertTrue(any(len(set(code)) < SLOTS for code in ALL_SECRETS))
        self.assertTrue(any(len(set(code)) == SLOTS for code in ALL_SECRETS))
        seen = []
        for seed in range(60):
            data = GAME.start({}, random.Random(seed))
            code = as_code(data["answer"])
            self.assertIsNotNone(code)
            seen.append(code)
        self.assertTrue(any(len(set(code)) < SLOTS for code in seen),
                        "60 random draws should include a repeated-colour secret")

    def test_same_seed_same_secret(self):
        self.assertEqual(GAME.start({}, random.Random(123)).get("answer"),
                         GAME.start({}, random.Random(123)).get("answer"))

    def test_restart_avoids_the_previous_public_answer(self):
        rng = FixedRng((1, 2, 3, 4))
        previous = {"answer": [0, 0, 0, 0]}
        data = GAME.restart({}, rng, previous)
        self.assertEqual(data["answer"], [1, 2, 3, 4])
        offered = rng.calls[0]
        self.assertEqual(len(offered), len(ALL_SECRETS) - 1)
        self.assertNotIn((0, 0, 0, 0), offered)
        self.assertIn((0, 0, 0, 1), offered)
        # 40 consecutive rounds never repeat the previous answer.
        rng2 = random.Random(999)
        data = GAME.start({}, rng2)
        for _ in range(40):
            previous_view = GAME.public(data)
            next_data = GAME.restart({}, rng2, previous_view)
            self.assertNotEqual(next_data["answer"], data["answer"])
            data = next_data

    def test_restart_ignores_a_malformed_previous_answer(self):
        for bad in ([0, 1, 2], [0, 1, 2, 9], "0123", None, True, [0, 1, 2, True]):
            with self.subTest(bad=bad):
                rng = FixedRng((5, 5, 5, 5))
                data = GAME.restart({}, rng, {"answer": bad})
                self.assertEqual(data["answer"], [5, 5, 5, 5])
                self.assertIsNone(data["best_attempts"])
        # A still-playing view has no answer key, so nothing is excluded.
        rng = FixedRng((0, 0, 0, 0))
        data = GAME.restart({}, rng, GAME.public(new_data((0, 0, 0, 0))))
        self.assertEqual(len(rng.calls[0]), len(ALL_SECRETS))

    def test_restart_keeps_only_a_valid_best_record(self):
        for best in (1, 2, 4, 7, 8):
            data = GAME.restart({}, FixedRng((0, 0, 1, 1)), {"best_attempts": best})
            self.assertEqual(data["best_attempts"], best)
            self.assertIs(data["new_best_attempts"], False)
            self.assertEqual(data["guesses"], [])
            self.assertEqual(data["hints_used"], 0)
        for bad in (0, -1, 9, 99, True, False, "3", 3.0, None, [], {}, 4.0, 10 ** 6):
            with self.subTest(bad=bad):
                data = GAME.restart({}, FixedRng((0, 0, 1, 1)), {"best_attempts": bad})
                self.assertIsNone(data["best_attempts"])
        # Legacy alias best_guesses is accepted; a valid best_attempts wins.
        self.assertEqual(GAME.restart({}, FixedRng((0, 0, 1, 1)), {"best_guesses": 5})["best_attempts"], 5)
        both = {"best_attempts": 3, "best_guesses": 5}
        self.assertEqual(GAME.restart({}, FixedRng((0, 0, 1, 1)), both)["best_attempts"], 3)
        legacy_bad = {"best_attempts": 0, "best_guesses": 5}
        self.assertEqual(GAME.restart({}, FixedRng((0, 0, 1, 1)), legacy_bad)["best_attempts"], 5)

    def test_restart_tolerates_non_dict_previous_views(self):
        for bad in (None, [], "view", 7, True):
            data = GAME.restart({}, FixedRng((0, 0, 1, 1)), bad)
            self.assertEqual(data["answer"], [0, 0, 1, 1])
            self.assertIsNone(data["best_attempts"])
            self.assertEqual(data["guesses"], [])

    def test_restart_clears_a_finished_round_but_keeps_the_best(self):
        data = win_in(GAME, 3)
        view = GAME.public(data)
        self.assertEqual(view["best_attempts"], 3)
        fresh = GAME.restart({}, random.Random(5), view)
        self.assertEqual(fresh["best_attempts"], 3)
        self.assertEqual(fresh["guesses"], [])
        self.assertEqual(fresh["revealed"], [])
        self.assertEqual(fresh["hints_used"], 0)
        self.assertEqual(fresh["status"], STATUS_PLAYING)
        self.assertEqual(fresh["outcome"], "")
        self.assertIs(fresh["new_best_attempts"], False)
        self.assertEqual(fresh["last_event"], {"seq": 1, "type": "start"})
        new_view = GAME.public(fresh)
        self.assertNotIn("answer", new_view)
        self.assertEqual(new_view["attempts"], 0)
        self.assertEqual(new_view["best_attempts"], 3)
        # Hints also reset even if the previous round used them.
        hinted = win_in(GAME, 2, hints=2)
        fresh2 = GAME.restart({}, random.Random(6), GAME.public(hinted))
        self.assertEqual(fresh2["revealed"], [])
        self.assertEqual(fresh2["hints_used"], 0)

    def test_broken_rngs_still_deal_a_valid_secret(self):
        data = GAME.start({}, BrokenRng())
        self.assertIsNotNone(as_code(data["answer"]))
        self.assertEqual(len(data["answer"]), SLOTS)
        # randint-only RNG builds the code from fallback draws.
        data = GAME.start({}, NoChoiceRng([1, 0, 5, 2]))
        self.assertEqual(data["answer"], [1, 0, 5, 2])
        # A malformed pop from choice() falls back to randint too.
        for junk in (None, "abc", [0, 1], (0, 1, 2, 9), 42):
            with self.subTest(junk=junk):
                data = GAME.start({}, EmptyPoolRng(junk))
                self.assertIsNotNone(as_code(data["answer"]))
        # Avoidance works through the fallback path too.
        data = GAME.restart({}, BrokenRng(), {"answer": list(FALLBACK_SECRETS[0])})
        self.assertNotEqual(tuple(data["answer"]), FALLBACK_SECRETS[0])
        data = GAME.restart({}, NoChoiceRng(list(FALLBACK_SECRETS[0])), {"answer": list(FALLBACK_SECRETS[0])})
        self.assertNotEqual(tuple(data["answer"]), FALLBACK_SECRETS[0])
        data = GAME.restart({}, BrokenRng(), {"answer": [4, 4, 4, 4]})
        self.assertNotEqual(tuple(data["answer"]), (4, 4, 4, 4))


# =========================================================================== #
class SubmitLifecycleTests(unittest.TestCase):
    """Guess accounting, duplicate rejection and win/lose transitions."""

    def test_wrong_guess_costs_exactly_one_attempt_and_is_public(self):
        data = new_data((0, 1, 2, 3))
        turn = submit(GAME, data, (0, 2, 1, 4))
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(turn.feeling, "playful")
        self.assertIn("第 1 次猜测", turn.facts)
        self.assertIn("位置正确 1 个", turn.facts)
        self.assertIn("颜色正确但位置不对 2 个", turn.facts)
        self.assertIn("还剩 7 次机会", turn.facts)
        view = GAME.public(data)
        self.assertEqual(view["attempts"], 1)
        self.assertEqual(view["attempts_left"], 7)
        self.assertEqual(view["status"], STATUS_PLAYING)
        self.assertFalse(view["finished"])
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["guesses"], [{"colors": [0, 2, 1, 4], "exact": 1, "misplaced": 2}])
        self.assertEqual(view["last_event"], {
            "seq": 2, "type": "guess", "attempt": 1,
            "colors": [0, 2, 1, 4], "exact": 1, "misplaced": 2,
        })
        self.assertEqual(set(view["guesses"][0]), GUESS_KEYS)

    def test_guesses_are_kept_in_submission_order_with_recomputed_feedback(self):
        answer = (0, 0, 1, 1)
        codes = wrong_codes(answer, 3)
        data = new_data(answer)
        for code in codes:
            submit(GAME, data, code)
        view = GAME.public(data)
        self.assertEqual([entry["colors"] for entry in view["guesses"]], codes)
        for entry in view["guesses"]:
            self.assertEqual((entry["exact"], entry["misplaced"]),
                             evaluate_guess(answer, entry["colors"]))
        self.assertEqual([entry["colors"] for entry in data["guesses"]], codes)

    def test_exact_three_is_not_a_win(self):
        data = new_data((0, 1, 2, 3))
        turn = submit(GAME, data, (0, 1, 2, 4))
        self.assertFalse(turn.finished)
        self.assertEqual(GAME.public(data)["status"], STATUS_PLAYING)
        self.assertEqual(GAME.public(data)["guesses"][0]["exact"], 3)
        self.assertIsNone(GAME.public(data)["best_attempts"])

    def test_win_by_duplicate_coloured_secret(self):
        answer = (0, 0, 1, 1)
        data = new_data(answer)
        turn = submit(GAME, data, (0, 1, 0, 1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["guesses"][0], {"colors": [0, 1, 0, 1], "exact": 2, "misplaced": 2})
        turn = submit(GAME, data, (0, 0, 1, 1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(turn.feeling, "impressed")
        self.assertTrue(turn.generated)
        self.assertIn("第 2 次猜中", turn.facts)
        self.assertEqual(data["status"], STATUS_WON)
        self.assertEqual(data["outcome"], "puzzle_win")
        self.assertIs(data["new_best_attempts"], True)
        self.assertEqual(data["best_attempts"], 2)
        view = GAME.public(data)
        self.assertEqual(set(view), FINISHED_KEYS)
        self.assertTrue(view["finished"])
        self.assertEqual(view["status"], STATUS_WON)
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["answer"], [0, 0, 1, 1])
        self.assertEqual(view["attempts"], 2)
        self.assertEqual(view["attempts_left"], 6)
        self.assertEqual(view["best_attempts"], 2)
        self.assertTrue(view["new_best_attempts"])
        self.assertEqual(view["last_event"]["type"], "win")
        self.assertEqual(view["last_event"]["attempt"], 2)
        self.assertTrue(view["last_event"]["new_best_attempts"])

    def test_first_try_win_reports_a_new_best(self):
        data = new_data((4, 3, 2, 1))
        turn = submit(GAME, data, (4, 3, 2, 1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertIn("一发入魂", turn.facts)
        self.assertIn("新的最佳纪录：1 次猜中", turn.facts)
        self.assertEqual(data["best_attempts"], 1)
        self.assertIs(data["new_best_attempts"], True)
        self.assertEqual(GAME.public(data)["last_event"]["type"], "win")
        self.assertTrue(GAME.public(data)["new_best_attempts"])

    def test_eighth_wrong_guess_ends_as_puzzle_over_and_reveals_answer(self):
        answer = (0, 0, 1, 1)
        data = new_data(answer)
        codes = wrong_codes(answer, MAX_GUESSES)
        for index, code in enumerate(codes):
            before = copy.deepcopy(data)
            turn = submit(GAME, data, code)
            if index < MAX_GUESSES - 1:
                self.assertFalse(turn.finished)
                self.assertEqual(data["status"], "playing")
            else:
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "puzzle_over")
                self.assertTrue(turn.generated)
                self.assertIn("8 次机会用完", turn.facts)
                self.assertEqual(data["status"], STATUS_LOST)
                self.assertEqual(data["outcome"], "puzzle_over")
                self.assertIs(data["new_best_attempts"], False)
                self.assertIsNone(data["best_attempts"])
                self.assertEqual(before["guesses"], data["guesses"][:-1])
        view = GAME.public(data)
        self.assertEqual(set(view), FINISHED_KEYS)
        self.assertEqual(view["status"], STATUS_LOST)
        self.assertEqual(view["outcome"], "puzzle_over")
        self.assertTrue(view["finished"])
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["attempts"], 8)
        self.assertEqual(view["attempts_left"], 0)
        self.assertEqual(view["answer"], list(answer))
        self.assertFalse(view["new_best_attempts"])
        self.assertEqual(view["last_event"]["type"], "lose")
        self.assertEqual(view["last_event"]["attempt"], 8)
        self.assertNotIn("answer", data["last_event"])

    def test_win_on_the_eighth_guess_still_wins_and_sets_best(self):
        answer = (0, 0, 1, 1)
        data = new_data(answer)
        for code in wrong_codes(answer, MAX_GUESSES - 1):
            turn = submit(GAME, data, code)
            self.assertFalse(turn.finished)
        turn = submit(GAME, data, answer)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertIn("压线猜中", turn.facts)
        self.assertEqual(data["status"], STATUS_WON)
        self.assertEqual(data["best_attempts"], 8)
        self.assertIs(data["new_best_attempts"], True)
        view = GAME.public(data)
        self.assertEqual(view["attempts"], 8)
        self.assertEqual(view["attempts_left"], 0)
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertEqual(view["answer"], list(answer))
        self.assertEqual(view["new_best_attempts"], True)

    def test_after_a_win_every_submit_is_rejected_without_change(self):
        data = win_in(GAME, 2)
        before = copy.deepcopy(data)
        for payload in ({"action": "submit", "colors": list(data["answer"])},
                        {"action": "submit", "colors": [5, 4, 3, 2]},
                        '{"action":"submit","colors":[0,1,2]}',
                        "garbage"):
            with self.subTest(payload=str(payload)[:30]):
                turn = GAME.advance(data, payload, NoRng())
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "puzzle_win")
                self.assertEqual(data, before)
        view = GAME.public(data)
        self.assertEqual(view["attempts"], 2)
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertEqual(view["answer"], [0, 1, 2, 3])

    def test_after_a_loss_every_submit_is_rejected_without_change(self):
        answer = (0, 0, 1, 1)
        data = play_wrong(GAME, new_data(answer), MAX_GUESSES)
        self.assertEqual(data["status"], STATUS_LOST)
        before = copy.deepcopy(data)
        turn = submit(GAME, data, answer)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_over")
        self.assertEqual(data, before)
        turn = submit(GAME, data, [0, 0, 0, 0])
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_over")
        self.assertEqual(data, before)

    def test_duplicate_guess_is_rejected_without_cost(self):
        data = new_data((0, 1, 2, 3))
        first = submit(GAME, data, (0, 0, 0, 0))
        self.assertFalse(first.finished)
        attempts = data["guesses"]
        after_first = copy.deepcopy(data)
        turn = submit(GAME, data, (0, 0, 0, 0))
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertIn("已经猜过了", turn.facts)
        self.assertIn("不计次数", turn.facts)
        self.assertEqual(data, after_first)
        self.assertEqual(len(data["guesses"]), 1)
        view = GAME.public(data)
        self.assertEqual(view["attempts"], 1)
        self.assertEqual(view["attempts_left"], 7)
        # Also rejected through a JSON string.
        turn = GAME.advance(data, '{"action":"submit","colors":[0,0,0,0]}', NoRng())
        self.assertIn("已经猜过了", turn.facts)
        self.assertEqual(data, after_first)
        # A different ordering of the same colours is a fresh guess.
        turn = submit(GAME, data, (0, 0, 0, 1))
        self.assertFalse(turn.finished)
        self.assertEqual(len(data["guesses"]), 2)
        # Duplicate rejection does not consume RNG.
        self.assertEqual(data["guesses"][1]["colors"], [0, 0, 0, 1])

    def test_duplicate_of_a_wrong_guess_on_the_last_chance_does_not_finish(self):
        answer = (0, 0, 1, 1)
        data = new_data(answer)
        codes = wrong_codes(answer, MAX_GUESSES - 1)
        for code in codes:
            submit(GAME, data, code)
        before = copy.deepcopy(data)
        turn = submit(GAME, data, codes[-1])
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(data, before)
        self.assertEqual(GAME.public(data)["status"], STATUS_PLAYING)
        # The next distinct guess still ends the round normally.
        fresh = wrong_codes(answer, MAX_GUESSES)[-1]
        self.assertNotIn(fresh, codes)
        turn = submit(GAME, data, fresh)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_over")

    def test_advance_with_non_dict_state_is_safe(self):
        for bad in (None, [], "x", 5, True, (0, 1, 2, 3)):
            with self.subTest(bad=bad):
                turn = GAME.advance(bad, '{"action":"submit","colors":[0,1,2,3]}', NoRng())
                self.assertIsInstance(turn.facts, str)
                self.assertRegex(turn.facts, r"[\u4e00-\u9fff]")
                self.assertFalse(turn.finished)

    def test_advance_with_broken_answer_is_safe(self):
        for bad in (None, [0, 1, 2], [0, 1, 2, 9], "0123", [0, True, 1, 2]):
            with self.subTest(bad=bad):
                data = new_data((0, 1, 2, 3))
                data["answer"] = bad
                before = copy.deepcopy(data)
                turn = submit(GAME, data, (0, 1, 2, 3))
                self.assertFalse(turn.finished)
                self.assertEqual(data, before)
                self.assertRegex(turn.facts, r"[\u4e00-\u9fff]")

    def test_premature_full_history_reports_puzzle_over(self):
        answer = (0, 0, 1, 1)
        data = new_data(answer)
        data["guesses"] = [{"colors": code, "exact": 0, "misplaced": 0}
                           for code in wrong_codes(answer, MAX_GUESSES)]
        view = GAME.public(data)
        self.assertEqual(view["status"], "lost")
        self.assertEqual(view["outcome"], "puzzle_over")
        self.assertTrue(view["finished"])
        self.assertEqual(view["attempts"], 8)
        self.assertEqual(view["attempts_left"], 0)
        self.assertEqual(view["answer"], list(answer))
        before = copy.deepcopy(data)
        turn = submit(GAME, data, (2, 2, 2, 2))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_over")
        self.assertEqual(data, before)

    def test_a_finished_but_unmarked_winning_history_is_consistent(self):
        data = new_data((0, 1, 2, 3))
        data["guesses"] = [{"colors": [0, 1, 2, 3], "exact": 4, "misplaced": 0}]
        data["status"] = "playing"
        view = GAME.public(data)
        self.assertEqual(view["status"], "won")
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertTrue(view["finished"])
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["answer"], [0, 1, 2, 3])
        turn = submit(GAME, data, (0, 1, 2, 3))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")


# =========================================================================== #
class HintTests(unittest.TestCase):
    """Two positional hints per round, no attempt cost, no leaks."""

    def test_first_hint_reveals_slot_zero_without_costing_a_guess(self):
        answer = (2, 5, 0, 3)
        data = new_data(answer)
        turn = GAME.hint(data)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(turn.feeling, "playful")
        self.assertIn("第 1 位", turn.facts)
        self.assertIn("蜜黄", turn.facts)
        self.assertIn("不计入最佳纪录", turn.facts)
        self.assertIn("还剩 1 次位置提示", turn.facts)
        self.assertEqual(data["revealed"], [{"index": 0, "color": 2}])
        self.assertEqual(data["hints_used"], 1)
        self.assertEqual(data["guesses"], [])
        self.assertEqual(data["status"], STATUS_PLAYING)
        self.assertEqual(data["outcome"], "")
        self.assertEqual(data["last_event"], {
            "seq": 2, "type": "hint", "index": 0, "color": 2, "hints_used": 1,
        })
        view = GAME.public(data)
        self.assertEqual(view["attempts"], 0)
        self.assertEqual(view["attempts_left"], 8)
        self.assertEqual(view["hints_used"], 1)
        self.assertEqual(view["hints_left"], 1)
        self.assertTrue(view["hint_available"])
        self.assertEqual(view["revealed"], [{"index": 0, "color": 2}])
        self.assertNotIn("answer", view)
        self.assertEqual(view["last_event"], {
            "seq": 2, "type": "hint", "index": 0, "color": 2, "hints_used": 1,
        })

    def test_second_hint_reveals_the_next_slot_and_exhausts_hints(self):
        answer = (2, 5, 0, 3)
        data = new_data(answer)
        GAME.hint(data)
        turn = GAME.hint(data)
        self.assertFalse(turn.finished)
        self.assertIn("第 2 位", turn.facts)
        self.assertIn("紫晶", turn.facts)
        self.assertIn("位置提示已经用完", turn.facts)
        self.assertEqual(data["revealed"], [{"index": 0, "color": 2}, {"index": 1, "color": 5}])
        self.assertEqual(data["hints_used"], 2)
        self.assertEqual(data["guesses"], [])
        view = GAME.public(data)
        self.assertEqual(view["hints_used"], 2)
        self.assertEqual(view["hints_left"], 0)
        self.assertFalse(view["hint_available"])
        self.assertEqual(view["revealed"], [{"index": 0, "color": 2}, {"index": 1, "color": 5}])
        self.assertEqual(view["attempts"], 0)
        self.assertNotIn("answer", view)

    def test_third_hint_only_explains_and_never_changes_state(self):
        data = new_data((2, 5, 0, 3))
        GAME.hint(data)
        GAME.hint(data)
        before = copy.deepcopy(data)
        turn = GAME.hint(data)
        self.assertFalse(turn.finished)
        self.assertIn("用完", turn.facts)
        self.assertIn("没有改动", turn.facts)
        self.assertEqual(data, before)
        self.assertEqual(GAME.public(data), GAME.public(before))
        # The same cap applies through the JSON action.
        turn = GAME.advance(data, '{"action":"hint"}', NoRng())
        self.assertIn("用完", turn.facts)
        self.assertEqual(data, before)

    def test_each_hint_message_never_names_other_colours(self):
        # A unique-colour answer makes accidental extra reveals detectable.
        answer = (2, 5, 0, 3)
        other_names = [COLOR_NAMES[color] for color in range(COLOR_COUNT)
                       if color != answer[0]]
        data = new_data(answer)
        turn = GAME.hint(data)
        for name in other_names:
            self.assertNotIn(name, turn.facts)
        self.assertIn(COLOR_NAMES[answer[0]], turn.facts)
        remaining = [COLOR_NAMES[color] for color in range(COLOR_COUNT)
                     if color not in (answer[0], answer[1])]
        turn = GAME.hint(data)
        self.assertIn(COLOR_NAMES[answer[1]], turn.facts)
        for name in remaining:
            self.assertNotIn(name, turn.facts)
        serialized = json.dumps(GAME.public(data), ensure_ascii=False)
        self.assertNotIn('"answer"', serialized)

    def test_hint_does_not_touch_guesses_attempts_or_rng(self):
        data = new_data((2, 5, 0, 3))
        submit(GAME, data, (0, 0, 0, 0))
        submit(GAME, data, (1, 1, 1, 1))
        guesses_before = copy.deepcopy(data["guesses"])
        turn = GAME.advance(data, '{"action":"hint"}', NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual(data["guesses"], guesses_before)
        self.assertEqual(len(data["guesses"]), 2)
        self.assertEqual(data["hints_used"], 1)
        self.assertEqual(data["revealed"], [{"index": 0, "color": 2}])
        view = GAME.public(data)
        self.assertEqual(view["attempts"], 2)
        self.assertEqual(view["attempts_left"], 6)
        self.assertEqual([entry["exact"] for entry in view["guesses"]],
                         [entry["exact"] for entry in guesses_before])
        # The next hint reveals slot 1 regardless of the guesses.
        turn = GAME.advance(data, '{"action":"hint"}', NoRng())
        self.assertIn("第 2 位", turn.facts)
        self.assertEqual(data["hints_used"], 2)
        self.assertEqual(data["revealed"], [{"index": 0, "color": 2}, {"index": 1, "color": 5}])

    def test_hints_reveal_the_first_still_hidden_slot(self):
        answer = (2, 5, 0, 3)
        data = new_data(answer)
        data["revealed"] = [{"index": 2, "color": 0}]
        data["hints_used"] = 1
        GAME.hint(data)
        # Slot 0 is still hidden, so it is chosen before slot 1.
        self.assertEqual(data["revealed"], [{"index": 0, "color": 2}, {"index": 2, "color": 0}])
        self.assertEqual(data["hints_used"], 2)
        view = GAME.public(data)
        self.assertEqual(view["revealed"], [{"index": 0, "color": 2}, {"index": 2, "color": 0}])
        self.assertNotIn("answer", view)

    def test_hint_availability_and_counts(self):
        data = new_data((2, 5, 0, 3))
        self.assertTrue(GAME.public(data)["hint_available"])
        GAME.hint(data)
        self.assertTrue(GAME.public(data)["hint_available"])
        GAME.hint(data)
        self.assertFalse(GAME.public(data)["hint_available"])
        for total in (0, 1, 2):
            probe = new_data((2, 5, 0, 3))
            for _ in range(total):
                GAME.hint(probe)
            view = GAME.public(probe)
            self.assertEqual(view["hints_used"], total)
            self.assertEqual(view["hints_left"], MAX_HINTS - total)
            self.assertEqual(view["hints_used"] + view["hints_left"], MAX_HINTS)
            self.assertGreaterEqual(view["hints_left"], 0)

    def test_hint_after_a_win_loss_or_stop_is_explanation_only(self):
        won = win_in(GAME, 1)
        lost = play_wrong(GAME, new_data((0, 0, 1, 1)), MAX_GUESSES)
        stopped = new_data((0, 1, 2, 3))
        GAME.concede(stopped)
        for label, data in (("won", won), ("lost", lost), ("stopped", stopped)):
            with self.subTest(label=label):
                before = copy.deepcopy(data)
                view_before = GAME.public(data)
                turn = GAME.hint(data)
                self.assertFalse(turn.finished)
                self.assertRegex(turn.facts, r"[\u4e00-\u9fff]")
                self.assertEqual(data, before)
                self.assertEqual(GAME.public(data), view_before)
                # The JSON hint route on a terminal state returns the terminal
                # explanation and likewise leaves every field untouched.
                turn = GAME.advance(data, '{"action":"hint"}', NoRng())
                self.assertTrue(turn.finished)
                self.assertRegex(turn.facts, r"[\u4e00-\u9fff]")
                self.assertEqual(data, before)
                self.assertEqual(GAME.public(data), view_before)
                self.assertFalse(GAME.public(data)["hint_available"])

    def test_hint_message_on_terminal_states_is_truthful(self):
        won = win_in(GAME, 1)
        self.assertIn("猜中", GAME.hint(won).facts)
        lost = play_wrong(GAME, new_data((0, 0, 1, 1)), MAX_GUESSES)
        self.assertIn("结束", GAME.hint(lost).facts)
        stopped = new_data((0, 1, 2, 3))
        GAME.concede(stopped)
        self.assertIn("收起", GAME.hint(stopped).facts)

    def test_hint_with_broken_answer_is_safe(self):
        for bad in (None, [0, 1, 2], [0, 1, 2, 9], "0123"):
            with self.subTest(bad=bad):
                data = new_data((0, 1, 2, 3))
                data["answer"] = bad
                before = copy.deepcopy(data)
                turn = GAME.hint(data)
                self.assertFalse(turn.finished)
                self.assertEqual(data, before)
                self.assertRegex(turn.facts, r"[\u4e00-\u9fff]")
                view = GAME.public(data)
                self.assertEqual(view["revealed"], [])
                self.assertFalse(view["hint_available"])

    def test_hint_with_non_dict_data_is_safe(self):
        for bad in (None, [], "x", 5):
            turn = GAME.hint(bad)
            self.assertIsInstance(turn.facts, str)
            self.assertFalse(turn.finished)

    def test_corrupt_hint_counters_are_clamped(self):
        for stored, expected_used in ((99, 2), (2, 2), (1, 1), (-5, 0), ("x", 0), (True, 0), (1.0, 0)):
            with self.subTest(stored=stored):
                data = new_data((2, 5, 0, 3))
                data["hints_used"] = stored
                view = GAME.public(data)
                self.assertEqual(view["hints_used"], expected_used)
                self.assertEqual(view["hints_left"], MAX_HINTS - expected_used)
                self.assertGreaterEqual(view["hints_left"], 0)
                before = copy.deepcopy(data)
                turn = GAME.hint(data)
                if expected_used >= MAX_HINTS:
                    self.assertEqual(data, before)
                    self.assertIn("用完", turn.facts)
                else:
                    self.assertEqual(data["hints_used"], expected_used + 1)
                    self.assertEqual(len(data["revealed"]), 1)

    def test_revealed_entries_are_sanitised_and_colours_never_lie(self):
        answer = (2, 5, 0, 3)
        data = new_data(answer)
        data["revealed"] = [
            {"index": 3, "color": 0},          # wrong colour: forced to answer[3] == 3
            {"index": 3, "color": 1},          # duplicate slot: ignored
            {"index": 9, "color": 2},          # out of range: ignored
            {"index": -1, "color": 2},         # out of range: ignored
            {"index": True, "color": 2},       # bool index: ignored
            {"index": 1, "color": 5},          # valid
            None, "junk", 7,                   # junk entries
            {"index": 2, "color": 0},          # third valid entry: capped at MAX_HINTS
        ]
        data["hints_used"] = 0
        view = GAME.public(data)
        self.assertEqual(view["revealed"], [{"index": 1, "color": 5}, {"index": 3, "color": 3}])
        self.assertEqual(view["hints_used"], 2)
        self.assertEqual(view["hints_left"], 0)
        self.assertFalse(view["hint_available"])
        # Hint now refuses to reveal more and leaves the state untouched.
        before = copy.deepcopy(data)
        turn = GAME.hint(data)
        self.assertEqual(data, before)
        self.assertIn("用完", turn.facts)

    def test_revealed_colours_without_a_valid_answer_are_kept_but_answer_stays_hidden(self):
        data = new_data((0, 1, 2, 3))
        data["answer"] = None
        data["revealed"] = [{"index": 0, "color": 4}]
        data["hints_used"] = 1
        view = GAME.public(data)
        self.assertEqual(view["revealed"], [{"index": 0, "color": 4}])
        self.assertEqual(view["hints_used"], 1)
        self.assertEqual(view["hints_left"], 1)
        self.assertFalse(view["hint_available"])
        self.assertNotIn("answer", view)

    def test_advance_hint_route_matches_generic_hint_result(self):
        a = new_data((2, 5, 0, 3))
        b = new_data((2, 5, 0, 3))
        turn_a = GAME.advance(a, '{"action":"hint"}', NoRng())
        turn_b = GAME.hint(b)
        self.assertEqual(turn_a.facts, turn_b.facts)
        self.assertEqual(a, b)
        self.assertEqual(turn_a.finished, turn_b.finished)
        self.assertEqual(a["hints_used"], 1)


# =========================================================================== #
class BestRecordTests(unittest.TestCase):
    """best_attempts only follows eligible, strictly better hint-free wins."""

    def test_first_hint_free_win_sets_the_record(self):
        data = win_in(GAME, 4)
        view = GAME.public(data)
        self.assertEqual(view["best_attempts"], 4)
        self.assertTrue(view["new_best_attempts"])
        self.assertEqual(data["best_attempts"], 4)
        self.assertIs(data["new_best_attempts"], True)
        fresh = new_data((0, 1, 2, 3))
        for code in wrong_codes((0, 1, 2, 3), 3):
            submit(GAME, fresh, code)
        turn = submit(GAME, fresh, (0, 1, 2, 3))
        self.assertIn("新的最佳纪录：4 次猜中", turn.facts)

    def test_a_win_message_reports_the_new_record(self):
        data = win_in(GAME, 3)
        # Repeat the final submit on a fresh state to inspect its Turn text.
        fresh = new_data((0, 1, 2, 3))
        for code in wrong_codes((0, 1, 2, 3), 2):
            submit(GAME, fresh, code)
        turn = submit(GAME, fresh, (0, 1, 2, 3))
        self.assertIn("新的最佳纪录：3 次猜中", turn.facts)
        self.assertEqual(fresh["best_attempts"], 3)
        self.assertEqual(GAME.public(data)["best_attempts"], 3)

    def test_strictly_fewer_guesses_refreshes_the_record(self):
        data = win_in(GAME, 2, best=5)
        view = GAME.public(data)
        self.assertEqual(view["best_attempts"], 2)
        self.assertTrue(view["new_best_attempts"])
        fresh = new_data((0, 1, 2, 3), best=5)
        for code in wrong_codes((0, 1, 2, 3), 1):
            submit(GAME, fresh, code)
        turn = submit(GAME, fresh, (0, 1, 2, 3))
        self.assertIn("刷新最佳纪录：2 次猜中", turn.facts)
        self.assertIn("之前是 5 次", turn.facts)

    def test_equal_or_worse_win_keeps_the_old_record_without_new_best(self):
        for best, attempts, expected_new in ((3, 3, False), (2, 4, False), (1, 8, False), (8, 8, False)):
            with self.subTest(best=best, attempts=attempts):
                data = win_in(GAME, attempts, best=best)
                view = GAME.public(data)
                self.assertEqual(view["best_attempts"], best)
                self.assertIs(view["new_best_attempts"], expected_new)
                self.assertEqual(data["best_attempts"], best)
                self.assertIs(data["new_best_attempts"], expected_new)
        # A non-improving win still tells the player what the record is.
        data = new_data((0, 1, 2, 3), best=1)
        for code in wrong_codes((0, 1, 2, 3), 1):
            submit(GAME, data, code)
        turn = submit(GAME, data, (0, 1, 2, 3))
        self.assertIn("最佳纪录仍是 1 次猜中", turn.facts)

    def test_invalid_stored_best_is_ignored_and_a_clean_win_sets_a_fresh_record(self):
        for bad in (0, 9, -1, True, False, "3", 3.0, 4.0, None, [], {}, (3,)):
            with self.subTest(bad=bad):
                data = win_in(GAME, 2, best=bad)
                view = GAME.public(data)
                self.assertEqual(view["best_attempts"], 2)
                self.assertTrue(view["new_best_attempts"])
                self.assertEqual(data["best_attempts"], 2)

    def test_a_hinted_win_never_sets_a_record(self):
        for hints, attempts in ((1, 1), (1, 3), (2, 2), (2, 8)):
            with self.subTest(hints=hints, attempts=attempts):
                data = win_in(GAME, attempts, hints=hints)
                view = GAME.public(data)
                self.assertIsNone(view["best_attempts"])
                self.assertFalse(view["new_best_attempts"])
                self.assertIsNone(data["best_attempts"])
                self.assertIs(data["new_best_attempts"], False)
                self.assertIs(data["last_event"].get("new_best_attempts"), False)

    def test_hinted_win_keeps_the_previous_best_and_marks_not_new(self):
        for hints in (1, 2):
            with self.subTest(hints=hints):
                data = win_in(GAME, 2, best=5, hints=hints)
                view = GAME.public(data)
                self.assertEqual(view["best_attempts"], 5)
                self.assertFalse(view["new_best_attempts"])
                self.assertEqual(data["best_attempts"], 5)
                self.assertIs(data["new_best_attempts"], False)

    def test_hinted_win_message_says_it_does_not_count(self):
        data = new_data((0, 1, 2, 3), best=5)
        GAME.hint(data)
        turn = submit(GAME, data, (0, 1, 2, 3))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertIn("位置提示", turn.facts)
        self.assertIn("不计入最佳纪录", turn.facts)
        self.assertIn("最佳纪录仍是 5 次猜中", turn.facts)
        self.assertEqual(data["best_attempts"], 5)
        self.assertIs(data["new_best_attempts"], False)

    def test_hinted_win_without_previous_best_explains_how_to_earn_one(self):
        data = new_data((0, 1, 2, 3))
        GAME.hint(data)
        turn = submit(GAME, data, (0, 1, 2, 3))
        self.assertIn("不计入最佳纪录", turn.facts)
        self.assertIn("不用提示", turn.facts)
        self.assertIsNone(data["best_attempts"])
        self.assertFalse(GAME.public(data)["new_best_attempts"])

    def test_restart_preserves_the_best_for_a_later_clean_win(self):
        first = win_in(GAME, 5)
        view = GAME.public(first)
        self.assertEqual(view["best_attempts"], 5)
        second = GAME.restart({}, FixedRng((0, 1, 3, 2)), view)
        self.assertEqual(second["best_attempts"], 5)
        # Hint in the second round: win cannot improve the 5.
        GAME.hint(second)
        for code in wrong_codes((0, 1, 3, 2), 1):
            submit(GAME, second, code)
        submit(GAME, second, (0, 1, 3, 2))
        self.assertEqual(second["best_attempts"], 5)
        self.assertFalse(GAME.public(second)["new_best_attempts"])
        # Third round: a different secret, clean win in 2 refreshes it.
        third = GAME.restart({}, FixedRng((0, 1, 2, 3)), GAME.public(second))
        self.assertEqual(third["best_attempts"], 5)
        for code in wrong_codes((0, 1, 2, 3), 1):
            submit(GAME, third, code)
        submit(GAME, third, (0, 1, 2, 3))
        view3 = GAME.public(third)
        self.assertEqual(view3["best_attempts"], 2)
        self.assertTrue(view3["new_best_attempts"])

    def test_loss_and_stop_never_alter_or_clear_the_best(self):
        data = play_wrong(GAME, new_data((0, 0, 1, 1), best=5), MAX_GUESSES)
        self.assertEqual(data["best_attempts"], 5)
        view = GAME.public(data)
        self.assertEqual(view["best_attempts"], 5)
        self.assertFalse(view["new_best_attempts"])
        data = new_data((0, 1, 2, 3), best=5)
        GAME.concede(data)
        view = GAME.public(data)
        self.assertEqual(view["best_attempts"], 5)
        self.assertFalse(view["new_best_attempts"])
        self.assertEqual(data["best_attempts"], 5)

    def test_recorded_best_equal_to_attempts_is_required_for_new_best_flag(self):
        data = win_in(GAME, 3)
        data["best_attempts"] = 5
        view = GAME.public(data)
        self.assertFalse(view["new_best_attempts"])
        self.assertEqual(view["best_attempts"], 5)
        data["new_best_attempts"] = True
        data["best_attempts"] = 3
        data["hints_used"] = 1
        view = GAME.public(data)
        self.assertFalse(view["new_best_attempts"])
        # A best record with no matching winning attempt is not shown as new.
        weird = new_data((0, 1, 2, 3), best=2)
        weird["status"] = "won"
        weird["outcome"] = "puzzle_win"
        weird["new_best_attempts"] = True
        weird["guesses"] = [{"colors": [0, 1, 2, 3], "exact": 4, "misplaced": 0}]
        view = GAME.public(weird)
        self.assertEqual(view["best_attempts"], 2)
        self.assertFalse(view["new_best_attempts"])


# =========================================================================== #
class PublicViewTests(unittest.TestCase):
    """Allowlist, deep copies, viewer independence and corruption tolerance."""

    def test_playing_view_keys_are_exact(self):
        data = new_data((2, 5, 0, 3))
        view = GAME.public(data)
        self.assertEqual(set(view), BASE_KEYS)
        self.assertNotIn("answer", view)
        self.assertNotIn("secret", view)
        self.assertEqual(view["slots"], 4)
        self.assertEqual(view["colors"], 6)
        self.assertEqual(view["max_guesses"], 8)
        self.assertEqual(view["max_hints"], 2)
        self.assertEqual(view["status"], STATUS_PLAYING)
        self.assertFalse(view["finished"])
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["attempts"], 0)
        self.assertEqual(view["attempts_left"], 8)
        self.assertEqual(view["hints_used"], 0)
        self.assertEqual(view["hints_left"], 2)
        self.assertEqual(view["revealed"], [])
        self.assertEqual(view["guesses"], [])
        self.assertIsNone(view["best_attempts"])
        self.assertFalse(view["new_best_attempts"])
        self.assertEqual(view["last_event"], {"seq": 1, "type": "start"})

    def test_finished_view_has_exactly_one_extra_key_answer(self):
        for builder in (
            lambda: win_in(GAME, 2),
            lambda: play_wrong(GAME, new_data((0, 0, 1, 1)), MAX_GUESSES),
            lambda: (lambda d: (GAME.concede(d), d)[1])(new_data((0, 1, 2, 3))),
        ):
            data = builder()
            view = GAME.public(data)
            self.assertEqual(set(view), FINISHED_KEYS)
            self.assertIn("answer", view)
            self.assertEqual(view["answer"], list(data["answer"]))
            self.assertTrue(view["finished"])
            self.assertEqual(view["next"], "finished")
            self.assertEqual(view["status"], {"puzzle_win": "won", "puzzle_over": "lost",
                                              "stopped": "stopped"}[view["outcome"]])

    def test_no_forbidden_key_appears_anywhere_while_playing(self):
        data = new_data((2, 5, 0, 3))
        submit(GAME, data, (2, 5, 1, 3))
        GAME.hint(data)
        view = GAME.public(data)
        keys = collect_keys(view)
        for forbidden in FORBIDDEN_KEYS:
            self.assertNotIn(forbidden, keys)
        self.assertNotIn("answer", view)
        self.assertNotIn("secret", view)
        self.assertNotIn("solution", view)

    def test_viewer_never_changes_the_allowlist_or_data(self):
        data = new_data((2, 5, 0, 3))
        submit(GAME, data, (0, 0, 0, 0))
        GAME.hint(data)
        before = copy.deepcopy(data)
        views = [GAME.public(data, viewer) for viewer in ("human", "ai", None, "spectator", 5)]
        for view in views:
            self.assertEqual(view, views[0])
            self.assertEqual(set(view), BASE_KEYS)
            self.assertNotIn("answer", view)
        self.assertEqual(data, before)
        self.assertEqual(GAME.public(data, "ai"), views[0])

    def test_public_never_mutates_state(self):
        states = []
        d1 = new_data((2, 5, 0, 3))
        submit(GAME, d1, (0, 0, 0, 0))
        GAME.hint(d1)
        states.append(d1)
        states.append(win_in(GAME, 2))
        states.append(play_wrong(GAME, new_data((0, 0, 1, 1)), MAX_GUESSES))
        d4 = new_data((0, 1, 2, 3))
        GAME.concede(d4)
        states.append(d4)
        for data in states:
            before = copy.deepcopy(data)
            GAME.public(data)
            GAME.public(data, "ai")
            self.assertEqual(data, before)

    def test_view_containers_are_deep_copies_of_state_and_each_other(self):
        data = new_data((2, 5, 0, 3))
        submit(GAME, data, (0, 0, 1, 2))
        GAME.hint(data)
        data["last_event"] = {"seq": 9, "type": "guess", "attempt": 1,
                              "colors": [0, 0, 1, 2], "exact": 1, "misplaced": 2}
        before = copy.deepcopy(data)
        view = GAME.public(data)
        original = copy.deepcopy(view)
        view["guesses"][0]["colors"].append(9)
        view["guesses"][0]["exact"] = 99
        view["revealed"][0]["color"] = 5
        view["revealed"].append({"index": 3, "color": 3})
        view["rules"]["palette"][0]["name"] = "篡改"
        view["rules"]["feedback"]["exact"] = "篡改"
        view["last_event"]["colors"].append(9)
        self.assertEqual(data, before, "editing a view must not touch private state")
        fresh = GAME.public(data)
        self.assertEqual(fresh, original)
        self.assertEqual(fresh["rules"]["palette"][0]["name"], COLOR_NAMES[0])
        self.assertEqual(fresh["revealed"], [{"index": 0, "color": 2}])
        self.assertIsNot(fresh["rules"], RULES)
        self.assertIsNot(fresh["guesses"], data["guesses"])
        self.assertIsNot(fresh["guesses"][0], data["guesses"][0])
        # Two calls also return independent containers.
        again = GAME.public(data)
        again["rules"]["palette"][1]["symbol"] = "X"
        self.assertEqual(GAME.public(data)["rules"]["palette"][1]["symbol"], COLOR_SYMBOLS[1])

    def test_rules_carry_the_public_palette_and_legend(self):
        view = GAME.public(new_data())
        rules = view["rules"]
        self.assertEqual(rules["slots"], 4)
        self.assertEqual(rules["colors"], 6)
        self.assertEqual(rules["max_guesses"], 8)
        self.assertEqual(rules["max_hints"], 2)
        self.assertEqual(len(rules["palette"]), 6)
        self.assertEqual([item["id"] for item in rules["palette"]], list(range(6)))
        self.assertEqual([item["name"] for item in rules["palette"]], list(COLOR_NAMES))
        self.assertEqual([item["symbol"] for item in rules["palette"]], list(COLOR_SYMBOLS))
        self.assertIn("exact", rules["feedback"])
        self.assertIn("misplaced", rules["feedback"])
        self.assertIn("黑豆", rules["feedback"]["exact"])
        self.assertIn("白豆", rules["feedback"]["misplaced"])
        self.assertRegex(rules["summary"], r"[\u4e00-\u9fff]")

    def test_public_handles_non_dict_data(self):
        for bad in (None, [], "x", 5, True, (0, 1, 2, 3)):
            with self.subTest(bad=bad):
                view = GAME.public(bad)
                self.assertEqual(set(view), BASE_KEYS)
                self.assertEqual(view["guesses"], [])
                self.assertEqual(view["status"], STATUS_PLAYING)
                self.assertNotIn("answer", view)
                self.assertEqual(view["attempts"], 0)
                self.assertEqual(view["attempts_left"], 8)
                self.assertFalse(view["hint_available"])

    def test_corrupt_status_outcome_pairs_are_normalised_consistently(self):
        cases = [
            ({"status": "weird", "outcome": "puzzle_win"}, "playing", "", False),
            ({"status": "playing", "outcome": "puzzle_win"}, "playing", "", False),
            ({"status": "playing", "outcome": "stopped"}, "playing", "", False),
            ({"status": "won", "outcome": "puzzle_win"}, "won", "puzzle_win", True),
            ({"status": "lost", "outcome": "puzzle_over"}, "lost", "puzzle_over", True),
            ({"status": "stopped", "outcome": "stopped"}, "stopped", "stopped", True),
            ({"status": "won", "outcome": "stopped"}, "won", "puzzle_win", True),
            ({"status": "lost", "outcome": "puzzle_win"}, "lost", "puzzle_over", True),
            ({"status": "finished", "outcome": "puzzle_win"}, "won", "puzzle_win", True),
            ({"status": "finished", "outcome": "puzzle_over"}, "lost", "puzzle_over", True),
            ({"status": "finished", "outcome": "stopped"}, "stopped", "stopped", True),
            ({"status": "finished", "outcome": "weird"}, "playing", "", False),
            ({"status": None, "outcome": None}, "playing", "", False),
        ]
        for patch, status, outcome, finished in cases:
            with self.subTest(patch=patch):
                data = new_data((2, 5, 0, 3))
                data.update(patch)
                view = GAME.public(data)
                self.assertEqual(view["status"], status)
                self.assertEqual(view["outcome"], outcome)
                self.assertEqual(view["finished"], finished)
                self.assertEqual(view["next"], "finished" if finished else "human")
                self.assertEqual("answer" in view, finished)
                if finished:
                    self.assertEqual(view["answer"], [2, 5, 0, 3])

    def test_corrupt_fields_never_break_public(self):
        base = new_data((2, 5, 0, 3))
        mutations = [
            ("guesses", "not a list"), ("guesses", None), ("guesses", {"a": 1}),
            ("guesses", [None, "x", 5, [], {}, {"colors": "0123"}]),
            ("guesses", [{"colors": [0, 1, 2, 3, 4], "exact": 9, "misplaced": -1}]),
            ("guesses", [{"colors": [0, 1, 2, 3], "exact": "x", "misplaced": {}}]),
            ("guesses", [{"colors": [0, 1, 2, 3]}] * 20),
            ("revealed", "junk"), ("revealed", None),
            ("revealed", [{"index": 0}, {"color": 2}, "x", 7, {"index": 0, "color": 2}]),
            ("hints_used", "x"), ("hints_used", -4), ("hints_used", 10 ** 9),
            ("hints_used", True), ("hints_used", 1.5),
            ("best_attempts", "3"), ("best_attempts", 0), ("best_attempts", 9),
            ("best_attempts", True), ("best_attempts", 2.5), ("best_attempts", [3]),
            ("new_best_attempts", "yes"), ("new_best_attempts", 1),
            ("last_event", "junk"), ("last_event", {"type": "nope"}),
            ("last_event", {"type": "guess", "seq": -1, "attempt": "x",
                            "colors": [0, 1, 2, 9], "exact": 9, "misplaced": -1,
                            "answer": [2, 5, 0, 3], "secret": [2, 5, 0, 3]}),
            ("last_event", {"type": "win", "seq": 2 ** 100, "attempt": 99,
                            "colors": "0123", "new_best_attempts": "true"}),
            ("last_event", {"type": "hint", "index": 9, "color": -2, "hints_used": 99}),
            ("seq", "x"), ("seq", -3), ("seq", 10 ** 50),
            ("answer", None), ("answer", [0, 1, 2, 9]), ("answer", "0123"),
            ("answer", [0, 1, 2, True]), ("status", ["won"]), ("outcome", {"x": 1}),
        ]
        for field, value in mutations:
            with self.subTest(field=field, value=str(value)[:40]):
                data = copy.deepcopy(base)
                data[field] = value
                before = copy.deepcopy(data)
                try:
                    view = GAME.public(data)
                    GAME.public(data, "ai")
                except Exception as error:  # pragma: no cover - diagnostic
                    self.fail(f"public raised {type(error).__name__}: {error}")
                self.assertIsInstance(view, dict)
                self.assertEqual(data, before)
                self.assertIn("slots", view)
                self.assertEqual(view["slots"], 4)
                self.assertGreaterEqual(view["hints_left"], 0)
                self.assertLessEqual(view["hints_left"], MAX_HINTS)
                self.assertGreaterEqual(view["attempts_left"], 0)
                self.assertLessEqual(view["attempts_left"], MAX_GUESSES)
                self.assertLessEqual(len(view["guesses"]), MAX_GUESSES)
                self.assertLessEqual(len(view["revealed"]), MAX_HINTS)
                self.assertNotIn("secret", collect_keys(view))
                self.assertIn(view["status"], (STATUS_PLAYING, STATUS_WON, STATUS_LOST, STATUS_STOPPED))
                if view["status"] == STATUS_PLAYING:
                    self.assertNotIn("answer", view)
                # Every emitted guess row is a real 4-colour row with valid feedback.
                for guess in view["guesses"]:
                    self.assertEqual(set(guess), GUESS_KEYS)
                    self.assertIsNotNone(as_code(guess["colors"]))
                    self.assertIsInstance(guess["exact"], int)
                    self.assertIsInstance(guess["misplaced"], int)
                    self.assertGreaterEqual(guess["exact"], 0)
                    self.assertGreaterEqual(guess["misplaced"], 0)
                    self.assertLessEqual(guess["exact"] + guess["misplaced"], SLOTS)

    def test_corrupt_guesses_are_dropped_or_recomputed_not_trusted(self):
        data = new_data((0, 1, 2, 3))
        data["guesses"] = [
            None, 7, "junk", {},
            {"colors": [0, 1, 2], "exact": 0, "misplaced": 0},             # wrong length
            {"colors": [0, 1, 2, 9], "exact": 0, "misplaced": 0},           # bad colour
            {"colors": [True, 1, 2, 3], "exact": 0, "misplaced": 0},        # bool colour
            {"colors": [0, 1, 2, 3], "exact": "4", "misplaced": "0"},       # stored numbers junk
            {"colors": [0, 0, 0, 0], "exact": 99, "misplaced": 99},         # stored numbers lie
            {"colors": [4, 4, 4, 4], "exact": 0, "misplaced": 0},           # correct
        ]
        # Put the exact guess last so the cleaned history proves a win.
        data["guesses"][7], data["guesses"][9] = data["guesses"][9], data["guesses"][7]
        view = GAME.public(data)
        self.assertEqual(view["guesses"], [
            {"colors": [4, 4, 4, 4], "exact": 0, "misplaced": 0},
            {"colors": [0, 0, 0, 0], "exact": 1, "misplaced": 0},
            {"colors": [0, 1, 2, 3], "exact": 4, "misplaced": 0},
        ])
        # Recomputed exact=4 on the last row with stored status "playing" is a win.
        self.assertEqual(view["status"], "won")
        self.assertTrue(view["finished"])
        self.assertEqual(view["answer"], [0, 1, 2, 3])
        # History is capped at 8 valid rows and non-list history is empty.
        data["guesses"] = [{"colors": [4, 4, 4, 4], "exact": 0, "misplaced": 0}] * 12
        view = GAME.public(data)
        self.assertEqual(len(view["guesses"]), MAX_GUESSES)
        self.assertEqual(view["attempts"], MAX_GUESSES)
        self.assertEqual(view["attempts_left"], 0)
        self.assertEqual(view["status"], "lost")
        for bad_history in (None, "x", 5, {"0": "x"}):
            data["guesses"] = bad_history
            view = GAME.public(data)
            self.assertEqual(view["guesses"], [])
            self.assertEqual(view["attempts"], 0)

    def test_corrupt_last_event_is_whitelisted(self):
        data = new_data((2, 5, 0, 3), best=None)
        data["last_event"] = {
            "seq": 5, "type": "guess", "attempt": 2, "colors": [0, 0, 1, 1],
            "exact": 1, "misplaced": 2, "answer": [2, 5, 0, 3],
            "secret": [2, 5, 0, 3], "junk": "x",
        }
        view = GAME.public(data)
        self.assertEqual(view["last_event"], {
            "seq": 5, "type": "guess", "attempt": 2,
            "colors": [0, 0, 1, 1], "exact": 1, "misplaced": 2,
        })
        self.assertNotIn("answer", collect_keys(view["last_event"]))
        for junk in (None, [], "x", 5, {}, {"type": "evil"}, {"type": "start", "seq": -1}):
            data["last_event"] = junk
            view = GAME.public(data)
            if junk == {"type": "start", "seq": -1}:
                self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
            elif isinstance(junk, dict) and junk.get("type") == "start":
                self.assertEqual(view["last_event"]["type"], "start")
            else:
                self.assertIsNone(view["last_event"])

    def test_public_ignores_arbitrary_top_level_state_keys(self):
        data = new_data((2, 5, 0, 3))
        data.update({"secret": [2, 5, 0, 3], "answer_text": "蜜黄紫晶绯红翠绿",
                     "solution": [2, 5, 0, 3], "revealed_all": [2, 5, 0, 3],
                     "hack": {"answer": [2, 5, 0, 3]}})
        view = GAME.public(data)
        self.assertEqual(set(view), BASE_KEYS)
        serialized = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("蜜黄紫晶绯红翠绿", serialized)
        self.assertNotIn("revealed_all", serialized)
        self.assertNotIn('"secret"', serialized)
        self.assertNotIn('"solution"', serialized)


# =========================================================================== #
class CorruptStateBehaviourTests(unittest.TestCase):
    """Mutations on damaged states stay safe and self-consistent."""

    def test_valid_guess_after_corrupt_history_uses_cleaned_attempts(self):
        data = new_data((0, 1, 2, 3))
        data["guesses"] = [
            None, "x", {"colors": [0, 1, 2]},
            {"colors": [4, 4, 4, 4], "exact": 0, "misplaced": 0},
            {"colors": [0, 1, 2, 3], "exact": "bad", "misplaced": None},
        ]
        # With a known answer, the valid colours are rescored: [0,1,2,3] is a win,
        # so use a non-winning valid row instead to keep this round open.
        data["guesses"] = [
            None, "x", {"colors": [0, 1, 2]},
            {"colors": [4, 4, 4, 4], "exact": 0, "misplaced": 0},
            {"colors": [0, 0, 0, 0], "exact": "bad", "misplaced": None},
        ]
        before_len = len(GAME.public(data)["guesses"])
        self.assertEqual(before_len, 2)
        turn = submit(GAME, data, (1, 1, 1, 1))
        self.assertFalse(turn.finished)
        self.assertEqual(len(data["guesses"]), 3)
        view = GAME.public(data)
        self.assertEqual(view["attempts"], 3)
        self.assertEqual(view["attempts_left"], 5)
        self.assertEqual([entry["colors"] for entry in view["guesses"]],
                         [[4, 4, 4, 4], [0, 0, 0, 0], [1, 1, 1, 1]])
        for entry in view["guesses"]:
            self.assertEqual((entry["exact"], entry["misplaced"]),
                             evaluate_guess((0, 1, 2, 3), entry["colors"]))

    def test_advance_with_corrupt_guesses_container_restarts_history_cleanly(self):
        data = new_data((0, 1, 2, 3))
        data["guesses"] = {"not": "a list"}
        turn = submit(GAME, data, (4, 4, 4, 4))
        self.assertFalse(turn.finished)
        self.assertEqual(len(data["guesses"]), 1)
        self.assertEqual(data["guesses"][0], {"colors": [4, 4, 4, 4], "exact": 0, "misplaced": 0})
        self.assertEqual(GAME.public(data)["attempts"], 1)

    def test_advance_repairs_seq_from_corrupt_values(self):
        data = new_data((0, 1, 2, 3))
        data["seq"] = "oops"
        turn = submit(GAME, data, (4, 4, 4, 4))
        self.assertFalse(turn.finished)
        self.assertEqual(data["seq"], 2)
        self.assertEqual(data["last_event"]["seq"], 2)
        data["seq"] = -10
        GAME.hint(data)
        self.assertEqual(data["seq"], 3)
        data["seq"] = 10 ** 30
        submit(GAME, data, (5, 5, 5, 5))
        self.assertEqual(data["seq"], 10 ** 30 + 1)

    def test_concede_repairs_and_finishes_damaged_rounds(self):
        data = new_data((0, 1, 2, 3))
        data["guesses"] = [None, {"colors": [4, 4, 4, 4], "exact": 0, "misplaced": 0},
                           {"colors": [5, 5, 5, 5], "exact": 9, "misplaced": 9}]
        data["hints_used"] = 1
        data["revealed"] = [{"index": 0, "color": 2}]
        data["status"] = "weird"
        turn = GAME.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], STATUS_STOPPED)
        self.assertEqual(data["outcome"], "stopped")
        view = GAME.public(data)
        self.assertEqual(view["status"], STATUS_STOPPED)
        self.assertTrue(view["finished"])
        self.assertEqual(view["attempts"], 2)
        self.assertEqual(view["hints_used"], 1)
        self.assertEqual(view["answer"], [0, 1, 2, 3])
        self.assertFalse(view["new_best_attempts"])
        self.assertEqual(view["last_event"], {"seq": 2, "type": "concede"})

    def test_concede_with_broken_answer_does_not_leak(self):
        data = new_data((0, 1, 2, 3))
        data["answer"] = [0, 1, 2, 99]
        turn = GAME.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        view = GAME.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertTrue(view["finished"])
        self.assertNotIn("answer", view)
        self.assertNotIn("99", json.dumps(view["guesses"]))

    def test_concede_on_non_dict_data_is_safe(self):
        for bad in (None, [], "x", 5, True):
            turn = GAME.concede(bad)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "stopped")
            self.assertTrue(turn.generated)
            self.assertRegex(turn.facts, r"[\u4e00-\u9fff]")

    def test_corrupt_win_marked_stopped_still_shows_the_win(self):
        data = win_in(GAME, 1)
        turn = GAME.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["status"], STATUS_WON)
        self.assertEqual(GAME.public(data)["outcome"], "puzzle_win")
        self.assertEqual(GAME.public(data)["answer"], [0, 1, 2, 3])

    def test_hint_on_corrupt_revealed_beyond_limit_changes_nothing(self):
        data = new_data((2, 5, 0, 3))
        data["revealed"] = [{"index": 0, "color": 2}, {"index": 1, "color": 5},
                            {"index": 2, "color": 0}, {"index": 3, "color": 3}]
        before = copy.deepcopy(data)
        turn = GAME.hint(data)
        self.assertIn("用完", turn.facts)
        self.assertEqual(data, before)
        view = GAME.public(data)
        self.assertEqual(view["hints_used"], 2)
        self.assertEqual(view["hints_left"], 0)
        self.assertEqual(len(view["revealed"]), 2)
        self.assertNotIn("answer", view)

    def test_deeply_broken_state_battery_never_raises(self):
        weird_states = [
            None, {}, {"status": "won"}, {"status": "lost"}, {"status": "stopped"},
            {"answer": [2, 5, 0, 3], "status": "playing", "guesses": "x"},
            {"answer": [2, 5, 0, 3], "status": "playing", "revealed": {"index": 0}},
            {"answer": [2, 5, 0, 3], "status": "playing", "hints_used": 10 ** 90},
            {"answer": [2, 5, 0, 3], "status": "playing", "best_attempts": 10 ** 90},
            {"answer": [2, 5, 0, 3], "guesses": [{"colors": [2, 5, 0, 3], "exact": 4}],
             "status": "stopped", "outcome": "stopped"},
            {"answer": [2, 5, 0, 3], "guesses": [{"colors": [2, 5, 0, 3], "exact": 4}],
             "status": "playing", "last_event": {"type": "win", "seq": 8}},
            {"answer": [2, 5, 0, 3], "guesses": [{"colors": [2, 5, 0, 3], "exact": 4}],
             "status": "lost", "outcome": "puzzle_over"},
            {"answer": [2, 5, 0, 3], "status": "won", "outcome": "puzzle_win",
             "best_attempts": 1, "hints_used": 2, "new_best_attempts": True},
        ]
        for index, state in enumerate(weird_states):
            with self.subTest(index=index):
                try:
                    view = GAME.public(state)
                    GAME.hint(state)
                    GAME.describe_action(state, '{"action":"submit","colors":[0,1,2,3]}')
                    GAME.scene_details(view)
                except Exception as error:  # pragma: no cover - diagnostic
                    self.fail(f"state {index} raised {type(error).__name__}: {error}")
                self.assertIsInstance(view, dict)
                self.assertIn(view["status"], (STATUS_PLAYING, STATUS_WON, STATUS_LOST, STATUS_STOPPED))
                json.dumps(view, allow_nan=False)


# =========================================================================== #
class ConcedeAndRecordsTests(unittest.TestCase):
    """Concede semantics plus real state.py counting and best persistence."""

    def test_concede_playing_sets_stopped_and_keeps_history(self):
        data = new_data((0, 1, 2, 3), best=5)
        submit(GAME, data, (4, 4, 4, 4))
        GAME.hint(data)
        before = copy.deepcopy(data)
        turn = GAME.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(turn.feeling, "relaxed")
        self.assertTrue(turn.generated)
        self.assertIn("不计入胜负战绩", turn.facts)
        self.assertEqual(data["status"], STATUS_STOPPED)
        self.assertEqual(data["outcome"], "stopped")
        self.assertEqual(data["guesses"], before["guesses"])
        self.assertEqual(data["revealed"], before["revealed"])
        self.assertEqual(data["hints_used"], before["hints_used"])
        self.assertEqual(data["best_attempts"], 5)
        self.assertIs(data["new_best_attempts"], False)
        self.assertEqual(data["last_event"], {"seq": data["seq"], "type": "concede"})
        view = GAME.public(data)
        self.assertEqual(set(view), FINISHED_KEYS)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["next"], "finished")
        self.assertTrue(view["finished"])
        self.assertEqual(view["attempts"], 1)
        self.assertEqual(view["attempts_left"], 7)
        self.assertEqual(view["hints_used"], 1)
        self.assertEqual(view["hints_left"], 1)
        self.assertFalse(view["hint_available"])
        self.assertEqual(view["best_attempts"], 5)
        self.assertEqual(view["answer"], [0, 1, 2, 3])

    def test_concede_is_idempotent_and_terminal(self):
        data = new_data((0, 1, 2, 3))
        GAME.concede(data)
        snapshot = copy.deepcopy(data)
        turn = GAME.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data, snapshot)
        turn = submit(GAME, data, (0, 1, 2, 3))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data, snapshot)
        turn = GAME.advance(data, '{"action":"hint"}', NoRng())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data, snapshot)

    def test_concede_after_a_win_keeps_puzzle_win(self):
        data = win_in(GAME, 2)
        before = copy.deepcopy(data)
        turn = GAME.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(turn.feeling, "impressed")
        self.assertEqual(data, before)
        view = GAME.public(data)
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertEqual(view["status"], STATUS_WON)
        self.assertEqual(view["answer"], [0, 1, 2, 3])
        self.assertTrue(view["new_best_attempts"])

    def test_concede_after_a_loss_keeps_puzzle_over(self):
        data = play_wrong(GAME, new_data((0, 0, 1, 1)), MAX_GUESSES)
        before = copy.deepcopy(data)
        turn = GAME.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_over")
        self.assertEqual(data, before)
        self.assertEqual(GAME.public(data)["outcome"], "puzzle_over")

    def test_outcome_record_mapping_is_shared_and_stopped_is_uncounted(self):
        self.assertEqual(RECORD_OUTCOMES.get("puzzle_win"), "wins")
        self.assertEqual(RECORD_OUTCOMES.get("puzzle_over"), "losses")
        self.assertNotIn("stopped", RECORD_OUTCOMES)
        self.assertIn("best_attempts", BEST_FIELDS)

    def _room(self, data, outcome, mode="solo"):
        seats = []
        player_id = "p1"
        if mode == "party":
            seats = [
                {"seat": 0, "player_id": "p0", "name": "阿青"},
                {"seat": 1, "player_id": "p1", "name": "小满"},
                {"seat": 2, "player_id": "p2", "name": "知秋"},
            ]
            player_id = "p0"
        return Room("scope", "origin", "mastermind", "playing", 100, 200,
                    player_id=player_id, player_name="朋友", data=data,
                    last_public="本局结束", outcome=outcome, mode=mode,
                    seats=seats, ticket="ticket" if mode == "party" else "")

    def test_solo_win_counts_and_saves_best_through_state_finish(self):
        state = PlayState()
        data = win_in(GAME, 3)
        room = self._room(data, "puzzle_win")
        state.finish(room, "第 3 次猜中啦！", 150, registry())
        target = state.targets["origin"]
        stats = target.game_records["p1"]["mastermind"]
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["losses"], 0)
        self.assertEqual(stats["played"], 1)
        self.assertEqual(target.game_bests["p1"]["mastermind"], {"best_attempts": 3})
        self.assertEqual(target.last_room["view"]["best_attempts"], 3)
        self.assertEqual(target.last_room["view"]["status"], STATUS_WON)
        # A finished solo view round-trips into restart with the record intact.
        fresh = GAME.restart({}, FixedRng((1, 2, 3, 4)), target.game_bests["p1"]["mastermind"])
        self.assertEqual(fresh["best_attempts"], 3)
        self.assertEqual(fresh["guesses"], [])

    def test_solo_loss_counts_and_does_not_write_a_best(self):
        state = PlayState()
        data = play_wrong(GAME, new_data((0, 0, 1, 1)), MAX_GUESSES)
        room = self._room(data, "puzzle_over")
        state.finish(room, "八次机会用完啦。", 150, registry())
        target = state.targets["origin"]
        stats = target.game_records["p1"]["mastermind"]
        self.assertEqual(stats["wins"], 0)
        self.assertEqual(stats["losses"], 1)
        self.assertEqual(stats["played"], 1)
        # A stripped bests entry holding only None is harmless; no record exists.
        saved = target.game_bests.get("p1", {}).get("mastermind", {})
        self.assertIsNone(saved.get("best_attempts"))
        self.assertEqual(target.last_room["view"]["outcome"], "puzzle_over")

    def test_solo_stopped_is_not_counted_and_never_creates_a_best(self):
        state = PlayState()
        data = new_data((0, 1, 2, 3))
        GAME.hint(data)
        turn = GAME.concede(data)
        room = self._room(data, "stopped")
        state.finish(room, turn.facts, 150, registry())
        target = state.targets["origin"]
        self.assertNotIn("mastermind", target.game_records.get("p1", {}))
        saved = target.game_bests.get("p1", {}).get("mastermind", {})
        self.assertIsNone(saved.get("best_attempts"))
        self.assertEqual(target.last_room["view"]["outcome"], "stopped")
        self.assertEqual(target.last_room["view"]["status"], "stopped")

    def test_solo_hinted_win_does_not_save_a_best(self):
        state = PlayState()
        data = win_in(GAME, 2, hints=1)
        room = self._room(data, "puzzle_win")
        state.finish(room, "第 2 次猜中。", 150, registry())
        target = state.targets["origin"]
        stats = target.game_records["p1"]["mastermind"]
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["played"], 1)
        saved = target.game_bests.get("p1", {}).get("mastermind", {})
        self.assertIsNone(saved.get("best_attempts"))
        # A hinted win only ever leaves a harmless None, never a numeric best.
        self.assertFalse(any(
            isinstance(value, int) and not isinstance(value, bool)
            for key, value in saved.items() if key == "best_attempts"))

    def test_party_win_counts_for_every_seat_but_never_writes_bests(self):
        state = PlayState()
        data = win_in(GAME, 2)
        room = self._room(data, "puzzle_win", mode="party")
        state.finish(room, "好友队第 2 次猜中。", 150, registry())
        target = state.targets["origin"]
        for seat in ("p0", "p1", "p2"):
            stats = target.game_records[seat]["mastermind"]
            self.assertEqual(stats["wins"], 1)
            self.assertEqual(stats["party_wins"], 1)
            self.assertEqual(stats["played"], 1)
            self.assertEqual(stats["party_played"], 1)
        self.assertEqual(target.game_bests, {})
        self.assertEqual(target.last_room["party"], True)
        self.assertEqual(target.last_room["pvp"], False)
        # The round itself can report a fresh local best, but nothing is stored.
        self.assertEqual(target.last_room["view"]["best_attempts"], 2)
        # A party round always starts fresh: start()/restart without a view
        # cannot inherit a personal record from the room shell.
        fresh = GAME.start({}, FixedRng((0, 1, 2, 3)))
        self.assertIsNone(fresh["best_attempts"])

    def test_party_loss_counts_party_losses_for_every_seat(self):
        state = PlayState()
        data = play_wrong(GAME, new_data((0, 0, 1, 1)), MAX_GUESSES)
        room = self._room(data, "puzzle_over", mode="party")
        state.finish(room, "这局挑战结束。", 150, registry())
        target = state.targets["origin"]
        for seat in ("p0", "p1", "p2"):
            stats = target.game_records[seat]["mastermind"]
            self.assertEqual(stats["losses"], 1)
            self.assertEqual(stats["party_losses"], 1)
            self.assertEqual(stats["wins"], 0)
        self.assertEqual(target.game_bests, {})

    def test_party_stopped_is_not_counted_for_anyone(self):
        state = PlayState()
        data = new_data((0, 1, 2, 3))
        GAME.concede(data)
        room = self._room(data, "stopped", mode="party")
        state.finish(room, "这局先收起来。", 150, registry())
        target = state.targets["origin"]
        self.assertEqual(target.game_records, {})
        self.assertEqual(target.game_bests, {})


# =========================================================================== #
class RoomAndPartyTests(unittest.TestCase):
    """Framework projections, party parity, committed scenes and bridge text."""

    def setUp(self):
        self.reg = registry()

    def test_solo_public_room_snapshot(self):
        data = new_data((2, 5, 0, 3))
        submit(GAME, data, (4, 4, 4, 4))
        room = make_room(data)
        snapshot = public_room(room, self.reg)
        self.assertEqual(snapshot["game"], "mastermind")
        self.assertEqual(snapshot["name"], "猜珠")
        self.assertEqual(snapshot["script"], "games/mastermind.js")
        self.assertEqual(snapshot["phase"], "playing")
        self.assertEqual(snapshot["outcome"], "")
        self.assertEqual(snapshot["controls"], {"type": "custom", "again_label": "再来一局",
                                                "concede_label": "结束本局"})
        self.assertEqual(snapshot["view"], GAME.public(data))
        self.assertNotIn("answer", snapshot["view"])
        self.assertNotIn("pvp", snapshot)
        self.assertNotIn("party", snapshot)
        self.assertEqual(set(snapshot["view"]), BASE_KEYS)

    def test_party_public_room_is_the_same_solo_side_not_pvp(self):
        data = new_data((2, 5, 0, 3))
        submit(GAME, data, (4, 4, 4, 4))
        GAME.hint(data)
        room = make_room(data, mode="party")
        snapshot = public_room(room, self.reg)
        self.assertIs(snapshot["party"], True)
        self.assertIs(snapshot["pvp"], False)
        self.assertEqual(snapshot["mode"], "party")
        self.assertEqual([seat["name"] for seat in snapshot["seats"]],
                         ["阿青", "小满", "知秋", "听雨"])
        self.assertEqual(snapshot["view"], GAME.public(data))
        self.assertNotIn("answer", snapshot["view"])
        for forbidden in ("pvp", "my_turn", "winner_seat", "seat_names"):
            self.assertNotIn(forbidden, snapshot["view"])
        self.assertFalse(snapshot["view"]["finished"])

    def test_party_and_solo_gameplay_are_identical(self):
        a = new_data((2, 5, 0, 3))
        b = new_data((2, 5, 0, 3))
        turn_a = GAME.advance(a, '{"action":"submit","colors":[0,1,2,3]}', NoRng())
        turn_b = GAME.advance(b, '{"action":"submit","colors":[0,1,2,3]}', NoRng())
        self.assertEqual(turn_a, turn_b)
        self.assertEqual(a, b)
        self.assertIsNone(GAME.ai_delay(a))

    def test_finished_rooms_win_loss_stopped_have_consistent_views(self):
        won = win_in(GAME, 2)
        lost = play_wrong(GAME, new_data((0, 0, 1, 1)), MAX_GUESSES)
        stopped = new_data((0, 1, 2, 3), best=4)
        GAME.concede(stopped)
        cases = ((won, "puzzle_win", "won"), (lost, "puzzle_over", "lost"),
                 (stopped, "stopped", "stopped"))
        for data, outcome, status in cases:
            with self.subTest(outcome=outcome):
                room = make_room(data, outcome=outcome, last_public="本局结束")
                room.phase = "finished"
                snapshot = finished_room(room, "本局结束", self.reg)
                self.assertEqual(snapshot["phase"], "finished")
                self.assertEqual(snapshot["outcome"], outcome)
                self.assertEqual(snapshot["view"]["outcome"], outcome)
                self.assertEqual(snapshot["view"]["status"], status)
                self.assertTrue(snapshot["view"]["finished"])
                self.assertEqual(snapshot["view"]["next"], "finished")
                self.assertEqual(snapshot["script"], "games/mastermind.js")
                self.assertIn("answer", snapshot["view"])
        self.assertEqual(GAME.public(won)["best_attempts"], 2)
        self.assertEqual(GAME.public(stopped)["best_attempts"], 4)

    def test_party_finished_snapshots_and_committed_scenes(self):
        for outcome in ("puzzle_win", "puzzle_over", "stopped"):
            with self.subTest(outcome=outcome):
                if outcome == "puzzle_win":
                    data = win_in(GAME, 2)
                elif outcome == "puzzle_over":
                    data = play_wrong(GAME, new_data((0, 0, 1, 1)), MAX_GUESSES)
                else:
                    data = new_data((0, 1, 2, 3))
                    GAME.concede(data)
                room = make_room(data, mode="party", outcome=outcome, last_public="这局结束")
                room.phase = "finished"
                snapshot = finished_room(room, "这局结束", self.reg)
                self.assertIs(snapshot["party"], True)
                self.assertIs(snapshot["pvp"], False)
                self.assertEqual(snapshot["outcome"], outcome)
                scene = committed_scene(snapshot, self.reg)
                self.assertIs(scene["party"], True)
                self.assertEqual(scene["game"], "猜珠")
                expected_result = {"puzzle_win": "好友队完成挑战",
                                   "puzzle_over": "挑战结束，未完成目标",
                                   "stopped": "这局已收起"}[outcome]
                self.assertEqual(scene["result"], expected_result)
                self.assertEqual(scene["seat_names"], ["阿青", "小满", "知秋", "听雨"])
                self.assertNotIn("answer", collect_keys(scene))
                self.assertLessEqual(len(scene["revealed"]), MAX_HINTS)

    def test_committed_scene_never_carries_the_secret_colours(self):
        answer = (2, 5, 0, 3)
        data = new_data(answer)
        GAME.hint(data)
        room = make_room(data)
        playing_snapshot = public_room(room, self.reg)
        playing_scene = committed_scene(playing_snapshot, self.reg)
        self.assertEqual(playing_scene["progress"], "进行中")
        self.assertNotIn(answer, collect_keys(playing_scene))
        self.assertEqual(playing_scene["hints_used"], 1)
        self.assertEqual(playing_scene["revealed"], [{"index": 0, "color": 2}])
        self.assertEqual(playing_scene["status"], "playing")
        # A completed round's scene only states counts; no colour row is echoed.
        for builder, outcome, progress in (
            (lambda: win_in(GAME, 1, answer=answer), "puzzle_win", "已猜中"),
            (lambda: play_wrong(GAME, new_data(answer), MAX_GUESSES), "puzzle_over", "机会用完"),
        ):
            won = builder()
            room = make_room(won, outcome=outcome, last_public="结束")
            room.phase = "finished"
            snapshot = finished_room(room, "结束", self.reg)
            scene = committed_scene(snapshot, self.reg)
            self.assertEqual(scene["outcome"], outcome)
            self.assertEqual(scene["progress"], progress)
            text = json.dumps(scene, ensure_ascii=False)
            self.assertNotIn('"answer"', text)
            for name in COLOR_NAMES:
                self.assertNotIn(name, text)
            keys = collect_keys(scene)
            self.assertNotIn("guesses", keys)
            self.assertEqual(scene["revealed"], [])

    def test_committed_scene_solo_win_result_words(self):
        data = win_in(GAME, 3)
        room = make_room(data, outcome="puzzle_win", last_public="结束")
        room.phase = "finished"
        snapshot = finished_room(room, "结束", self.reg)
        scene = committed_scene(snapshot, self.reg)
        self.assertEqual(scene["game"], "猜珠")
        self.assertEqual(scene["result"], "用户完成挑战")
        self.assertEqual(scene["progress"], "已猜中")
        self.assertEqual(scene["status"], "won")
        self.assertEqual(scene["outcome"], "puzzle_win")
        self.assertEqual(scene["attempts"], 3)
        self.assertEqual(scene["attempts_left"], 5)
        self.assertEqual(scene["hints_used"], 0)
        self.assertEqual(scene["hints_left"], 2)
        self.assertEqual(scene["best_attempts"], 3)
        self.assertTrue(scene["new_best_attempts"])
        self.assertEqual(scene["last_result"], "第 3 次猜中彩珠，刷新最佳纪录 3 次")

    def test_committed_scene_solo_loss_and_stop(self):
        lost = play_wrong(GAME, new_data((0, 0, 1, 1)), MAX_GUESSES)
        room = make_room(lost, outcome="puzzle_over", last_public="结束")
        room.phase = "finished"
        scene = committed_scene(finished_room(room, "结束", self.reg), self.reg)
        self.assertEqual(scene["result"], "挑战结束，未完成目标")
        self.assertEqual(scene["progress"], "机会用完")
        self.assertEqual(scene["outcome"], "puzzle_over")
        self.assertEqual(scene["attempts"], 8)
        self.assertEqual(scene["attempts_left"], 0)
        self.assertNotIn("answer", collect_keys(scene))
        stopped = new_data((0, 1, 2, 3))
        GAME.concede(stopped)
        room = make_room(stopped, outcome="stopped", last_public="先收起来")
        room.phase = "finished"
        scene = committed_scene(finished_room(room, "先收起来", self.reg), self.reg)
        self.assertEqual(scene["result"], "这局已收起")
        self.assertEqual(scene["progress"], "已结束")
        self.assertEqual(scene["outcome"], "stopped")
        self.assertEqual(scene["last_result"], "主动结束了这一局")
        self.assertNotIn("answer", collect_keys(scene))

    def test_scene_details_tolerates_corrupt_views(self):
        for view in (None, {}, [], "x", {"status": "nope"}, {"guesses": "x"},
                     {"status": "won", "attempts": -5},
                     {"status": "lost", "best_attempts": "x", "hints_used": -2},
                     {"status": "playing", "attempts": 999, "best_attempts": True}):
            with self.subTest(view=str(view)[:40]):
                details = GAME.scene_details(view)
                if view in (None, {}, [], "x"):
                    self.assertIsNone(details)
                else:
                    self.assertIsInstance(details, dict)
                    self.assertInternalCounts(details)

    def assertInternalCounts(self, details):
        """Shared sanity check for scene_details outputs."""
        self.assertGreaterEqual(details["attempts"], 0)
        self.assertLessEqual(details["attempts"], MAX_GUESSES)
        self.assertGreaterEqual(details["attempts_left"], 0)
        self.assertLessEqual(details["attempts_left"], MAX_GUESSES)
        self.assertEqual(details["attempts"] + details["attempts_left"], MAX_GUESSES)
        self.assertGreaterEqual(details["hints_used"], 0)
        self.assertLessEqual(details["hints_used"], MAX_HINTS)
        self.assertEqual(details["hints_used"] + details["hints_left"], MAX_HINTS)
        self.assertNotIn("answer", details)
        for name in COLOR_NAMES:
            self.assertNotIn(name, json.dumps(details, ensure_ascii=False))

    def test_scene_details_progress_for_a_fresh_playing_round(self):
        details = GAME.scene_details(GAME.public(new_data((2, 5, 0, 3))))
        self.assertEqual(details["progress"], "进行中")
        self.assertEqual(details["attempts"], 0)
        self.assertEqual(details["attempts_left"], 8)
        self.assertEqual(details["hints_used"], 0)
        self.assertEqual(details["hints_left"], 2)
        self.assertEqual(details["revealed"], [])
        self.assertEqual(details["last_result"], "刚刚开局，还没有猜测")
        self.assertIsNone(details["best_attempts"])
        self.assertFalse(details["new_best_attempts"])
        self.assertInternalCounts(details)


# =========================================================================== #
class BridgeAndTextTests(unittest.TestCase):
    """opening / instructions / describe_action texts and tokens."""

    def test_opening_is_complete_chinese_and_hides_the_answer(self):
        data = new_data((2, 5, 0, 3), best=4)
        turn = GAME.opening(data)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertIn("猜珠", turn.facts)
        self.assertIn("4", turn.facts)
        self.assertIn("8", turn.facts)
        self.assertIn("黑豆", turn.facts)
        self.assertIn("白豆", turn.facts)
        self.assertIn("提示", turn.facts)
        self.assertIn("最佳纪录是 4 次", turn.facts)
        for name in COLOR_NAMES:
            self.assertNotIn(name, turn.facts)
        self.assertNotIn("答案是", turn.facts)
        fresh = GAME.opening(new_data())
        self.assertIn("不用提示猜中", fresh.facts)

    def test_instructions_document_the_whole_contract(self):
        text = GAME.instructions(new_data((2, 5, 0, 3), best=3))
        self.assertIsInstance(text, str)
        self.assertGreater(len(text), 600)
        for token in ("mastermind", "Mastermind", "猜珠", "4", "6", "8", "2",
                      "exact", "misplaced", "puzzle_win", "puzzle_over", "stopped",
                      "hint", "revealed", "best_attempts", "new_best_attempts",
                      "restart", "start", "rng.choice", "party", "黑豆", "白豆",
                      "不计入", "answer", "secret", "JSON", "action", "submit"):
            self.assertIn(token, text, f"instructions should mention {token!r}")
        self.assertIn("最佳纪录是 3 次", text)
        self.assertIn("还没有跨局最佳纪录", GAME.instructions(new_data()))
        self.assertNotIn("答案是", text)

    def test_describe_action_never_leaks_or_echoes_noise(self):
        data = new_data((2, 5, 0, 3))
        self.assertEqual(GAME.describe_action(data, '{"action":"submit","colors":[0,1,2,3]}'),
                         "提交猜珠猜测：绯红♥、琥珀▲、蜜黄★、翠绿◆")
        self.assertEqual(GAME.describe_action(data, {"action": "submit", "colors": [5, 4, 3, 2]}),
                         "提交猜珠猜测：紫晶■、湖蓝●、翠绿◆、蜜黄★")
        self.assertEqual(GAME.describe_action(data, '{"action":"hint"}'), "请求猜珠的位置提示")
        self.assertEqual(GAME.describe_action(data, '{"action":" HINT "}'), "请求猜珠的位置提示")
        for junk in ("", None, 5, [], {}, "x" * 300, '{"action":"submit","colors":[0,1,2]}',
                     '{"action":"submit","colors":[0,1,2,9]}', "not json", '{"action":"evil"}'):
            with self.subTest(junk=str(junk)[:30]):
                line = GAME.describe_action(data, junk)
                self.assertEqual(line, "尝试提交猜珠猜测（输入无效）")
                self.assertLess(len(line), 60)
                for name in COLOR_NAMES:
                    self.assertNotIn(name, line)
        self.assertEqual(data, new_data((2, 5, 0, 3)))

    def test_code_text_is_public_and_uses_names_and_symbols(self):
        self.assertEqual(code_text((2, 5, 0, 3)), "蜜黄★、紫晶■、绯红♥、翠绿◆")
        self.assertEqual(code_text([0, 0, 0, 0]), "绯红♥、绯红♥、绯红♥、绯红♥")
        self.assertEqual(code_text(None), "（无效彩珠）")
        self.assertEqual(code_text([0, 1, 2]), "（无效彩珠）")

    def test_ai_turn_is_a_harmless_statement(self):
        import asyncio
        turn = asyncio.run(GAME.ai_turn(new_data(), NoRng(), None))
        self.assertFalse(turn.finished)
        self.assertIn("猜珠", turn.facts)
        self.assertIn("没有 AI 回合", turn.facts)
        self.assertIsNone(GAME.ai_delay(new_data()))


# =========================================================================== #
class FrontendWiringTests(unittest.TestCase):
    """Static checks that the ES module and stylesheet match the contract."""

    @classmethod
    def setUpClass(cls):
        cls.js = JS_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")

    def test_files_exist_and_are_not_empty(self):
        self.assertTrue(JS_PATH.is_file(), f"missing {JS_PATH}")
        self.assertTrue(CSS_PATH.is_file(), f"missing {CSS_PATH}")
        self.assertGreater(len(self.js), 4000)
        self.assertGreater(len(self.css), 4000)

    def test_js_is_an_es_module_with_the_render_contract(self):
        self.assertRegex(self.js, r"export\s+function\s+render\s*\(\s*root\s*,\s*room\s*,\s*api\s*\)")
        self.assertRegex(self.js, r"import\s+\{[^}]*\b(el|button)\b[^}]*\}\s+from\s+[\"']\.\./ui\.js[\"']")
        self.assertIn("return { update, destroy }", self.js.replace(" ", " ").replace("{update,destroy}", "{ update, destroy }"))
        self.assertRegex(self.js, r"function\s+update\s*\(")
        self.assertRegex(self.js, r"function\s+destroy\s*\(")
        self.assertIn("destroyed = true", self.js)
        self.assertIn("clearTimeout", self.js)
        self.assertIn("api.move", self.js)

    def test_js_has_no_external_dependencies(self):
        for needle in ("http://", "https://", "//cdn", "import(", "fetch(", "XMLHttpRequest", "WebSocket"):
            self.assertNotIn(needle, self.js, f"JS should not use {needle}")
        self.assertNotRegex(self.js, r"<script|<link|@import")
        self.assertNotIn("@import", self.css)
        self.assertNotRegex(self.css, r"url\(\s*['\"]?https?://")
        self.assertNotIn("cdn", self.css.lower())

    def test_js_uses_the_required_stable_selectors(self):
        for token in ("mastermind-palette", "mastermind-slot", "mastermind-submit",
                      "mastermind-clear", "mastermind-backspace", "mastermind-row",
                      "mastermind-feedback", "mastermind-status", "mastermind-revealed",
                      "mastermind-history", "dataset.color", "dataset.index",
                      "dataset.exact", "dataset.misplaced"):
            self.assertTrue(token in self.js, f"JS should use {token}")

    def test_js_covers_required_interactions_and_a11y(self):
        for token in ("keydown", "Backspace", "Enter", "aria-label", "aria-live",
                      "aria-pressed", "role"):
            self.assertTrue(token in self.js, f"JS should use {token}")
        for name in COLOR_NAMES:
            self.assertTrue(name in self.js, f"palette name {name} should be in JS")
        for symbol in COLOR_SYMBOLS:
            self.assertTrue(symbol in self.js, f"palette symbol {symbol} should be in JS")
        # Spectator, pause, pending, finished states are all handled.
        for token in ("spectator", "paused", "pending", "finished"):
            self.assertTrue(token in self.js, f"JS should handle {token}")
        # The renderer must not create the shared-shell buttons itself: hint,
        # pause / resume, concede and "again" all belong to the room shell.
        for label in ("结束本局", "再来一局", "暂停", "继续游戏", "位置提示"):
            self.assertNotIn(f'button("{label}"', self.js,
                             f"renderer should leave the {label} button to the shell")
        self.assertNotRegex(self.js, r'className\s*=\s*["\'][^"\']*(结束本局|再来一局)')
        self.assertNotIn("api.hint", self.js, "the renderer must not call the server hint directly")
        self.assertNotIn("action: \"hint\"", self.js)
        self.assertNotIn("action:\"hint\"", self.js)

    def test_css_is_scoped_and_covers_stable_selectors(self):
        for selector in (".mastermind", ".mastermind-palette", ".mastermind-slot",
                         ".mastermind-submit", ".mastermind-clear", ".mastermind-backspace",
                         ".mastermind-row", ".mastermind-feedback", ".mastermind-status",
                         ".mastermind-revealed", ".mastermind-history"):
            self.assertTrue(selector in self.css, f"CSS should style {selector}")
        self.assertIn("prefers-reduced-motion", self.css)
        self.assertIn("overflow", self.css)
        self.assertIn("touch-action", self.css)
        self.assertIn(":focus-visible", self.css)
        self.assertNotIn("@import", self.css)
        # Every top-level rule must be scoped by a .mastermind* selector or a
        # host-side :has() hook / keyframes / custom property declaration.
        stripped = re.sub(r"/\*.*?\*/", "", self.css, flags=re.S)
        # Unwrap at-rules so every inner selector is checked on its own.
        stripped = re.sub(
            r"@keyframes\s+[^{]+\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", " ", stripped)
        for at_rule in ("@media", "@container", "@supports", "@layer"):
            stripped = re.sub(rf"{at_rule}[^{{]*\{{", "\n", stripped)
        allowed_hosts = (".mastermind", ".game-view:has(.mastermind", ".room-card:has(.mastermind")
        checked = 0
        for match in re.finditer(r"([^{}]+)\{", stripped):
            prelude = match.group(1).strip()
            if not prelude or prelude.startswith("@"):
                continue
            for selector in prelude.split(","):
                selector = selector.strip()
                if not selector:
                    continue
                checked += 1
                self.assertTrue(selector.startswith(allowed_hosts),
                                f"unscoped CSS selector: {selector[:90]}")
        self.assertGreater(checked, 30, "selector scoping check should see real rules")

    def test_css_and_js_agree_on_the_six_colour_palette(self):
        for index, (name, symbol) in enumerate(zip(COLOR_NAMES, COLOR_SYMBOLS)):
            with self.subTest(color=index):
                self.assertIn(f'data-bead="{index}"', self.css)
                self.assertIn(name, self.js)
                self.assertIn(symbol, self.js)
        # Beads (data-bead) — not the interactive palette keys (data-color) — are
        # styled per colour, so `.mastermind-palette [data-color="0"]` resolves
        # to exactly one button (the QA selector) while every bead keeps its hue.
        styled = set(re.findall(r"\[data-bead=\"([0-5])\"\]", self.css))
        self.assertEqual(styled, {"0", "1", "2", "3", "4", "5"})
        self.assertIn("dataset.bead", self.js)
        self.assertIn('key.dataset.color = String(item.id)', self.js)

    def test_js_uses_generic_room_fields_and_defensive_helpers(self):
        for token in ("room.view", "room.phase", "room.spectator", "last_reply"):
            self.assertTrue(token in self.js, f"JS should read {token}")
        for helper in ("Number.isInteger", "Array.isArray", "typeof"):
            self.assertTrue(helper in self.js, f"JS should guard types with {helper}")
        # Animate only when motion is welcome.
        self.assertIn("@media (prefers-reduced-motion: reduce)", self.css)


if __name__ == "__main__":
    unittest.main(verbosity=2)
