"""Tests for 成语密语 (idiom_wordle): vocabulary, Wordle marks, safe payloads,
lifecycle, hints, public-view redaction, party rules and frontend wiring.

Run from the repository root:
    python -m unittest discover -s tests -p "test_idiom_wordle.py" -q
"""

import asyncio
import copy
import inspect
import json
import random
import re
import shutil
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import astrbot_plugin_play_together.idiom_wordle as iw  # noqa: E402
from astrbot_plugin_play_together import idioms  # noqa: E402
from astrbot_plugin_play_together.framework import (  # noqa: E402
    PVP_GAMES,
    committed_scene,
    finished_room,
    public_room,
)
from astrbot_plugin_play_together.game_api import Game  # noqa: E402
from astrbot_plugin_play_together.games import GAMES  # noqa: E402
from astrbot_plugin_play_together.idiom_wordle import (  # noqa: E402
    ANSWER_POOL,
    FALLBACK_ANSWERS,
    HINT_POSITION,
    IDIOM_WORDLE_KEYS,
    LENGTH,
    MARK_LABELS,
    MAX_ATTEMPTS,
    MAX_PAYLOAD_LENGTH,
    MIN_VOCABULARY,
    OUTCOMES,
    RULES,
    STATES,
    STATUS_FINISHED,
    STATUS_PLAYING,
    VOCABULARY,
    WordleInputError,
    IdiomWordleGame,
    evaluate_guess,
    extract_guess,
    score_guess,
    validate_guess,
)
from astrbot_plugin_play_together.state import RECORD_OUTCOMES, Room  # noqa: E402
from astrbot_plugin_play_together.word_games import WORD_GAMES  # noqa: E402

ANSWER = "画蛇添足"
REVEAL_KEYS = {"length", "max_attempts", "attempts", "attempts_left", "guesses",
               "status", "finished", "outcome", "next", "last_event", "rules"}
PUBLIC_KEYS = REVEAL_KEYS | {"hint", "answer"}
GUESS_KEYS = {"attempt", "guess", "marks", "result", "labels", "characters"}
STATE_KEYS = {"answer", "guesses", "status", "outcome", "hint_used", "seq", "last_event"}
# All words here differ from ANSWER; every one of them shares no character with
# ANSWER, so each is an all-absent guess that still consumes one attempt.
WRONGS = ("守株待兔", "对牛弹琴", "三心二意", "人山人海", "风花雪月",
          "一如既往", "一帆风顺", "难分难解", "难舍难分", "一无所有",
          "无所事事", "人尽其才", "人才济济", "心口如一", "万众一心")
NOT_A_WORD = "子丑寅卯"

WEB = Path(__file__).resolve().parents[1] / "web"


class FixedRng:
    """Returns one scripted word and records every candidate sequence."""

    def __init__(self, pick):
        self.pick = pick
        self.calls = []

    def choice(self, seq):
        seq = list(seq)
        self.calls.append(seq)
        if self.pick not in seq:
            raise AssertionError(f"{self.pick!r} was not offered ({len(seq)} candidates)")
        return self.pick


class FirstRng:
    """Returns the first candidate offered (records the pool for assertions)."""

    def __init__(self):
        self.calls = []

    def choice(self, seq):
        seq = list(seq)
        self.calls.append(seq)
        return seq[0]


class NoRng:
    """Raises if anything tries to consume RNG for a non-random operation."""

    def choice(self, seq):
        raise AssertionError("rng.choice must not be used here")

    def randint(self, low, high):
        raise AssertionError("rng.randint must not be used here")


def new_data(answer=ANSWER):
    """A pristine state dictionary shaped exactly like ``game.start``."""
    return {
        "answer": answer,
        "guesses": [],
        "status": STATUS_PLAYING,
        "outcome": "",
        "hint_used": False,
        "seq": 1,
        "last_event": {"seq": 1, "type": "start"},
    }


def registry():
    """Local registry so framework projections work even before root wiring."""
    table = dict(GAMES)
    table.setdefault("idiom_wordle", IdiomWordleGame())
    return table


def make_room(data, mode="solo", outcome="", phase="playing", last_public="开局"):
    seats = []
    if mode == "party":
        seats = [
            {"seat": 0, "player_id": "p0", "name": "阿青"},
            {"seat": 1, "player_id": "p1", "name": "小满"},
            {"seat": 2, "player_id": "p2", "name": "知秋"},
        ]
    return Room(
        scope="scope", origin="origin", game="idiom_wordle", phase=phase,
        updated=100.0, expires=200.0, player_id="p0" if mode == "party" else "p1",
        player_name="阿青" if mode == "party" else "朋友", data=data, revision=3,
        last_public=last_public, messages=[], outcome=outcome, mode=mode,
        seats=seats, ticket="mock-ticket" if mode == "party" else "",
    )


def play_wrong(game, data, count, start=0):
    for index in range(start, start + count):
        turn = game.advance(data, WRONGS[index], NoRng())
        if index + 1 < MAX_ATTEMPTS:
            assert not turn.finished, turn.facts
        else:
            assert turn.finished and turn.outcome == "puzzle_over", turn.facts
    return data


def play_win(game, data):
    """Solve ``data`` immediately by submitting its answer."""
    return game.advance(data, data["answer"], NoRng())


# =========================================================================== #
# Vocabulary and metadata
# =========================================================================== #
class VocabularyTests(unittest.TestCase):
    def test_shared_idioms_has_961_words(self):
        self.assertEqual(len(idioms.WORDS), 961)

    def test_vocabulary_has_961_filtered_words(self):
        self.assertEqual(len(VOCABULARY), 961)

    def test_vocabulary_is_a_frozenset(self):
        self.assertIsInstance(VOCABULARY, frozenset)

    def test_vocabulary_is_a_separate_object_from_shared_words(self):
        self.assertIsNot(VOCABULARY, idioms.WORDS)

    def test_vocabulary_is_a_subset_of_shared_words(self):
        self.assertTrue(VOCABULARY <= idioms.WORDS)

    def test_every_vocabulary_word_is_four_characters(self):
        self.assertEqual([word for word in VOCABULARY if len(word) != LENGTH], [])

    def test_every_vocabulary_character_is_han(self):
        han4 = re.compile(r"^[\u3400-\u4dbf\u4e00-\u9fff]{4}$")
        self.assertEqual([word for word in VOCABULARY if not han4.fullmatch(word)], [])

    def test_vocabulary_equals_filtered_shared_words(self):
        expected = frozenset(word for word in idioms.WORDS if len(word) == 4)
        self.assertEqual(VOCABULARY, expected)

    def test_answer_pool_is_sorted_and_unique(self):
        self.assertEqual(list(ANSWER_POOL), sorted(ANSWER_POOL))
        self.assertEqual(len(ANSWER_POOL), len(set(ANSWER_POOL)))

    def test_answer_pool_covers_vocabulary(self):
        self.assertEqual(set(ANSWER_POOL), set(VOCABULARY))

    def test_vocabulary_exceeds_minimum_size(self):
        self.assertGreaterEqual(len(VOCABULARY), MIN_VOCABULARY)

    def test_fallback_answers_are_real_vocabulary_words(self):
        for word in FALLBACK_ANSWERS:
            with self.subTest(word=word):
                self.assertIn(word, VOCABULARY)

    def test_non_word_probe_is_really_missing(self):
        self.assertNotIn(NOT_A_WORD, VOCABULARY)

    def test_fixed_answer_is_in_vocabulary(self):
        self.assertIn(ANSWER, VOCABULARY)

    def test_test_guesses_are_in_vocabulary_and_distinct(self):
        self.assertEqual(len(set(WRONGS)), len(WRONGS))
        for word in WRONGS:
            with self.subTest(word=word):
                self.assertIn(word, VOCABULARY)
                self.assertNotEqual(word, ANSWER)


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.game = IdiomWordleGame()

    def test_game_is_a_game_subclass(self):
        self.assertIsInstance(self.game, Game)

    def test_name(self):
        self.assertEqual(self.game.name, "成语密语")

    def test_short_name(self):
        self.assertEqual(self.game.short_name, "成语密语")

    def test_aliases_cover_contract_terms(self):
        aliases = set(self.game.aliases)
        for term in ("成语密语", "成语猜字", "成语密码", "idiom wordle", "wordle", "成语密语猜词"):
            with self.subTest(term=term):
                self.assertIn(term, aliases)

    def test_alias_spellings_are_lowercase(self):
        self.assertEqual([alias for alias in self.game.aliases if alias != alias.casefold()], [])

    def test_icon_is_single_character_yi(self):
        self.assertEqual(self.game.icon, "谜")
        self.assertEqual(len(self.game.icon), 1)

    def test_icon_is_unique_among_registered_games(self):
        others = [handler.icon for key, handler in GAMES.items() if key != "idiom_wordle"]
        self.assertNotIn(self.game.icon, others)

    def test_category_is_word_games(self):
        self.assertIs(self.game.category, WORD_GAMES)
        self.assertEqual(self.game.category.key, "word")
        self.assertEqual(self.game.category.label, "文字益智")

    def test_duration_is_two_to_five_minutes(self):
        self.assertEqual(self.game.duration, "2–5 分钟")

    def test_web_script(self):
        self.assertEqual(self.game.web_script, "games/idiom-wordle.js")

    def test_description_is_non_empty_and_has_no_secret(self):
        self.assertTrue(self.game.description.strip())
        for word in VOCABULARY:
            with self.subTest(word=word):
                self.assertNotIn(word, self.game.description)
                break

    def test_keys_constant(self):
        self.assertEqual(IDIOM_WORDLE_KEYS, ("idiom_wordle",))

    def test_not_a_pvp_game(self):
        self.assertNotIn("idiom_wordle", PVP_GAMES)

    def test_controls_type_and_shared_labels(self):
        controls = self.game.controls(new_data())
        self.assertEqual(set(controls), {"type", "again_label", "concede_label"})
        self.assertEqual(controls["type"], "custom")
        self.assertEqual(controls["again_label"], "再来一局")
        self.assertEqual(controls["concede_label"], "结束本局")

    def test_ai_delay_is_always_none(self):
        self.assertIsNone(self.game.ai_delay(new_data()))
        self.assertIsNone(self.game.ai_delay(play_wrong(self.game, new_data(), 1)))

    def test_ai_turn_is_harmless_and_generated(self):
        data = new_data()
        before = copy.deepcopy(data)
        turn = asyncio.run(self.game.ai_turn(data, NoRng(), None))
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertNotIn(ANSWER, turn.facts)
        self.assertIsNotNone(turn.facts)

    def test_ai_turn_is_a_coroutine_function(self):
        self.assertTrue(inspect.iscoroutinefunction(self.game.ai_turn))

    def test_quick_messages_are_pairs(self):
        self.assertTrue(self.game.quick_messages)
        for item in self.game.quick_messages:
            with self.subTest(item=item):
                self.assertEqual(len(item), 2)
                self.assertTrue(all(isinstance(part, str) and part.strip() for part in item))

    def test_quick_messages_never_contain_any_answer(self):
        text = "".join(label + prompt for label, prompt in self.game.quick_messages)
        for word in VOCABULARY:
            with self.subTest(word=word):
                self.assertNotIn(word, text)

    def test_rules_copy_cannot_mutate_module_constant(self):
        rules = self.game.public(new_data())["rules"]
        rules["marks"]["exact"] = "hacked"
        rules["summary"] = "hacked"
        self.assertEqual(RULES["marks"]["exact"], "位置和字都正确")
        self.assertNotEqual(RULES["summary"], "hacked")

    def test_mark_labels_cover_all_states(self):
        self.assertEqual(set(MARK_LABELS), set(STATES))
        self.assertTrue(all(isinstance(label, str) and label for label in MARK_LABELS.values()))

    def test_outcomes_are_core_known_puzzle_outcomes(self):
        self.assertEqual(set(OUTCOMES), {"puzzle_win", "puzzle_over", "stopped"})
        self.assertEqual(RECORD_OUTCOMES["puzzle_win"], "wins")
        self.assertEqual(RECORD_OUTCOMES["puzzle_over"], "losses")
        self.assertNotIn("stopped", RECORD_OUTCOMES)

    def test_hint_position_constant_is_inside_the_word(self):
        self.assertEqual(HINT_POSITION, 2)
        self.assertTrue(1 <= HINT_POSITION <= LENGTH)


# =========================================================================== #
# Wordle feedback algorithm
# =========================================================================== #
class EvaluateGuessTests(unittest.TestCase):
    def test_all_exact(self):
        self.assertEqual(evaluate_guess("画蛇添足", "画蛇添足"), ["exact"] * 4)

    def test_all_absent(self):
        self.assertEqual(evaluate_guess("画蛇添足", "守株待兔"), ["absent"] * 4)

    def test_single_present(self):
        self.assertEqual(evaluate_guess("画蛇添足", "足智多谋"),
                         ["present", "absent", "absent", "absent"])

    def test_single_exact_and_other_absent(self):
        self.assertEqual(evaluate_guess("画蛇添足", "画龙点睛"),
                         ["exact", "absent", "absent", "absent"])

    def test_exact_takes_priority_over_present(self):
        self.assertEqual(evaluate_guess("一如既往", "一往无前"),
                         ["exact", "present", "absent", "absent"])

    def test_exact_at_the_end(self):
        self.assertEqual(evaluate_guess("一帆风顺", "风调雨顺"),
                         ["present", "absent", "absent", "exact"])

    def test_duplicate_guess_overflow_marked_absent(self):
        # "一心一意" has two 一; "一丝不苟" has only one 一, so the second 一 is grey.
        self.assertEqual(evaluate_guess("一丝不苟", "一心一意"),
                         ["exact", "absent", "absent", "absent"])

    def test_answer_duplicate_with_exact_and_present(self):
        # answer 一心一意: guess 万众一心 hits the first 一 as exact and the
        # second 一 as present.
        self.assertEqual(evaluate_guess("一心一意", "万众一心"),
                         ["absent", "absent", "exact", "present"])

    def test_present_uses_the_answer_count_not_the_guess_count(self):
        self.assertEqual(evaluate_guess("一心一意", "心口如一"),
                         ["present", "absent", "absent", "present"])

    def test_two_exact_for_repeated_characters(self):
        self.assertEqual(evaluate_guess("一心一意", "三心二意"),
                         ["absent", "exact", "absent", "exact"])

    def test_synthetic_two_exact_two_absent(self):
        self.assertEqual(evaluate_guess("一五一十", "一一一一"),
                         ["exact", "absent", "exact", "absent"])

    def test_synthetic_present_consumes_last_copy(self):
        self.assertEqual(evaluate_guess("一二三一", "一四一一"),
                         ["exact", "absent", "absent", "exact"])

    def test_synthetic_left_to_right_duplicate_assignment(self):
        self.assertEqual(evaluate_guess("一二三一", "四一一一"),
                         ["absent", "present", "absent", "exact"])

    def test_both_sides_duplicated(self):
        self.assertEqual(evaluate_guess("难分难解", "难舍难分"),
                         ["exact", "absent", "exact", "present"])

    def test_both_sides_duplicated_reversed(self):
        self.assertEqual(evaluate_guess("难舍难分", "难分难解"),
                         ["exact", "present", "exact", "absent"])

    def test_both_share_two_letters_as_present(self):
        self.assertEqual(evaluate_guess("一无所有", "无所事事"),
                         ["present", "present", "absent", "absent"])

    def test_exact_present_and_absent_mixed(self):
        self.assertEqual(evaluate_guess("心口如一", "心服口服"),
                         ["exact", "absent", "present", "absent"])
        self.assertEqual(evaluate_guess("心服口服", "心口如一"),
                         ["exact", "present", "absent", "absent"])

    def test_extra_repeated_letters_in_a_real_idiom_pair(self):
        self.assertEqual(evaluate_guess("人尽其才", "人才济济"),
                         ["exact", "present", "absent", "absent"])

    def test_answer_with_duplicate_character(self):
        self.assertEqual(evaluate_guess("人山人海", "山清水秀"),
                         ["present", "absent", "absent", "absent"])
        self.assertEqual(evaluate_guess("人山人海", "人云亦云"),
                         ["exact", "absent", "absent", "absent"])

    def test_marks_length_and_vocabulary(self):
        marks = evaluate_guess("画蛇添足", "守株待兔")
        self.assertIsInstance(marks, list)
        self.assertEqual(len(marks), 4)
        self.assertTrue(all(mark in STATES for mark in marks))

    def test_inputs_are_not_mutated(self):
        answer, guess = "一心一意", "万众一心"
        evaluate_guess(answer, guess)
        self.assertEqual(answer, "一心一意")
        self.assertEqual(guess, "万众一心")

    def test_score_guess_alias(self):
        self.assertIs(score_guess, evaluate_guess)

    def test_empty_strings(self):
        self.assertEqual(evaluate_guess("", ""), [])

    def test_mismatched_lengths_raise(self):
        with self.assertRaises(ValueError):
            evaluate_guess("一心一意", "一心")
        with self.assertRaises(ValueError):
            evaluate_guess("一心", "一心一意")

    def test_non_strings_raise(self):
        with self.assertRaises(ValueError):
            evaluate_guess("一心一意", None)
        with self.assertRaises(ValueError):
            evaluate_guess(["一"], "一")

    def test_exact_iff_characters_equal_at_position(self):
        rng = random.Random(2026)
        chars = list("画蛇添足一心一意人山海")
        for _ in range(200):
            answer = "".join(rng.choice(chars) for _ in range(4))
            guess = "".join(rng.choice(chars) for _ in range(4))
            marks = evaluate_guess(answer, guess)
            expected = [i for i in range(4) if answer[i] == guess[i]]
            self.assertEqual([i for i, mark in enumerate(marks) if mark == "exact"], expected)

    def test_present_counts_never_exceed_answer_or_guess_counts(self):
        rng = random.Random(77)
        chars = list("一心一意万众如山画蛇添足")
        for _ in range(300):
            answer = "".join(rng.choice(chars) for _ in range(4))
            guess = "".join(rng.choice(chars) for _ in range(4))
            marks = evaluate_guess(answer, guess)
            for char, count in Counter(guess).items():
                present = sum(1 for g, mark in zip(guess, marks) if g == char and mark == "present")
                exact = sum(1 for g, mark in zip(guess, marks) if g == char and mark == "exact")
                self.assertLessEqual(present, max(0, Counter(answer)[char] - exact))

    def test_reference_algorithm_agrees_on_random_real_idioms(self):
        rng = random.Random(31)
        pool = sorted(VOCABULARY)
        for _ in range(250):
            answer = rng.choice(pool)
            guess = rng.choice(pool)
            marks = evaluate_guess(answer, guess)
            # Independent reference implementation: for every guessed character
            # count total matches and allocate exact copies first, then present.
            reference = ["absent"] * 4
            for index in range(4):
                if guess[index] == answer[index]:
                    reference[index] = "exact"
            remaining_answer = Counter(
                answer[index] for index in range(4) if reference[index] != "exact")
            for index in range(4):
                if reference[index] == "exact":
                    continue
                char = guess[index]
                if remaining_answer[char] > 0:
                    reference[index] = "present"
                    remaining_answer[char] -= 1
            self.assertEqual(marks, reference, (answer, guess))

    def test_all_exact_only_when_words_are_equal(self):
        rng = random.Random(5)
        pool = sorted(VOCABULARY)
        for _ in range(100):
            answer = rng.choice(pool)
            guess = rng.choice(pool)
            all_exact = evaluate_guess(answer, guess) == ["exact"] * 4
            self.assertEqual(all_exact, answer == guess)


# =========================================================================== #
# Payload extraction and validation
# =========================================================================== #
class ExtractGuessTests(unittest.TestCase):
    def test_plain_idiom(self):
        self.assertEqual(extract_guess("画蛇添足"), "画蛇添足")

    def test_plain_idiom_with_surrounding_whitespace(self):
        self.assertEqual(extract_guess("  画蛇添足\n"), "画蛇添足")

    def test_inner_whitespace_is_removed(self):
        self.assertEqual(extract_guess("画 蛇 添 足"), "画蛇添足")
        self.assertEqual(extract_guess("画\u3000蛇\u3000添\u3000足"), "画蛇添足")

    def test_quotes_and_brackets_are_trimmed(self):
        for payload in ("「画蛇添足」", "“画蛇添足”", '"画蛇添足"', "《画蛇添足》"):
            with self.subTest(payload=payload):
                self.assertEqual(extract_guess(payload), "画蛇添足")

    def test_trailing_punctuation_is_trimmed(self):
        self.assertEqual(extract_guess("画蛇添足。"), "画蛇添足")
        self.assertEqual(extract_guess("画蛇添足！"), "画蛇添足")
        self.assertEqual(extract_guess("画蛇添足?"), "画蛇添足")

    def test_json_string_object(self):
        self.assertEqual(extract_guess('{"guess": "画蛇添足"}'), "画蛇添足")

    def test_json_object_with_spaces(self):
        self.assertEqual(extract_guess(' { "guess" : "画 蛇 添 足" } '), "画蛇添足")

    def test_dict_payload(self):
        self.assertEqual(extract_guess({"guess": "画蛇添足"}), "画蛇添足")

    def test_dict_with_extra_keys(self):
        self.assertEqual(extract_guess({"guess": "画蛇添足", "room": "x"}), "画蛇添足")

    def test_dict_is_not_mutated(self):
        payload = {"guess": " 画蛇添足 "}
        extract_guess(payload)
        self.assertEqual(payload, {"guess": " 画蛇添足 "})

    def test_empty_string_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess("")

    def test_whitespace_only_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess("   \t\n")

    def test_none_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess(None)

    def test_integer_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess(1234)

    def test_list_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess(["画", "蛇", "添", "足"])

    def test_bad_json_rejected_friendly(self):
        with self.assertRaises(WordleInputError) as caught:
            extract_guess('{"guess": "画蛇添足"')
        self.assertIn("JSON", caught.exception.message)
        self.assertIn("不计次数", caught.exception.message)

    def test_json_array_rejected(self):
        with self.assertRaises(WordleInputError) as caught:
            extract_guess('["画蛇添足"]')
        self.assertIn("不计次数", caught.exception.message)

    def test_json_missing_guess_rejected(self):
        with self.assertRaises(WordleInputError) as caught:
            extract_guess('{"word": "画蛇添足"}')
        self.assertIn("guess", caught.exception.message)

    def test_json_non_string_guess_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess('{"guess": 1234}')
        with self.assertRaises(WordleInputError):
            extract_guess({"guess": ["画蛇添足"]})

    def test_json_empty_guess_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess('{"guess": "   "}')

    def test_too_long_plain_input_rejected(self):
        with self.assertRaises(WordleInputError) as caught:
            extract_guess("一" * (MAX_PAYLOAD_LENGTH + 1))
        self.assertIn("太长", caught.exception.message)

    def test_too_long_json_input_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess("{" + " " * (MAX_PAYLOAD_LENGTH + 1) + "}")

    def test_too_long_dict_guess_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess({"guess": "一" * (MAX_PAYLOAD_LENGTH + 1)})

    def test_short_guess_rejected(self):
        with self.assertRaises(WordleInputError) as caught:
            extract_guess("画蛇添")
        self.assertIn("四个汉字", caught.exception.message)
        self.assertIn("不计次数", caught.exception.message)

    def test_long_guess_rejected(self):
        with self.assertRaises(WordleInputError) as caught:
            extract_guess("画蛇添足啦")
        self.assertIn("四个汉字", caught.exception.message)

    def test_emoji_guess_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess("😀😀😀😀")

    def test_latin_guess_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess("word")

    def test_mixed_guess_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess("画蛇a足")

    def test_digit_guess_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess("画蛇1足")

    def test_punctuation_inside_guess_rejected(self):
        with self.assertRaises(WordleInputError):
            extract_guess("画、蛇添足")

    def test_validate_guess_accepts_vocabulary_word(self):
        self.assertEqual(validate_guess("画蛇添足"), "画蛇添足")

    def test_validate_guess_accepts_json_word(self):
        self.assertEqual(validate_guess('{"guess":"画蛇添足"}'), "画蛇添足")

    def test_validate_guess_rejects_non_word(self):
        with self.assertRaises(WordleInputError) as caught:
            validate_guess(NOT_A_WORD)
        self.assertIn("不在本局词库", caught.exception.message)
        self.assertIn("不计次数", caught.exception.message)

    def test_validate_guess_rejects_non_vocab_even_if_cjk(self):
        with self.assertRaises(WordleInputError):
            validate_guess("龘龘龘龘")

    def test_validate_guess_uses_supplied_vocabulary(self):
        self.assertEqual(validate_guess("画蛇添足", {"画蛇添足"}), "画蛇添足")
        with self.assertRaises(WordleInputError):
            validate_guess("画蛇添足", {"一心一意"})

    def test_error_codes_are_set(self):
        cases = {"": "empty", "画蛇": "length", "word": "script",
                 '{"x": 1}': "payload", "子丑寅卯": "vocabulary"}
        for payload, code in cases.items():
            with self.subTest(payload=payload):
                with self.assertRaises(WordleInputError) as caught:
                    validate_guess(payload)
                self.assertEqual(caught.exception.code, code)


# =========================================================================== #
# start / restart
# =========================================================================== #
class StartRestartTests(unittest.TestCase):
    def setUp(self):
        self.game = IdiomWordleGame()

    def test_start_state_shape(self):
        data = self.game.start({}, FixedRng(ANSWER))
        self.assertEqual(set(data), STATE_KEYS)
        self.assertEqual(data["answer"], ANSWER)
        self.assertEqual(data["guesses"], [])
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["outcome"], "")
        self.assertIs(data["hint_used"], False)
        self.assertEqual(data["seq"], 1)
        self.assertEqual(data["last_event"], {"seq": 1, "type": "start"})

    def test_start_answer_in_vocabulary(self):
        for seed in range(20):
            data = self.game.start({}, random.Random(seed))
            self.assertIn(data["answer"], VOCABULARY)

    def test_start_uses_rng_choice_over_the_whole_pool(self):
        rng = FixedRng(ANSWER)
        self.game.start({}, rng)
        self.assertEqual(len(rng.calls), 1)
        self.assertEqual(len(rng.calls[0]), len(VOCABULARY))
        self.assertIn(ANSWER, rng.calls[0])

    def test_start_has_no_secret_extra_keys(self):
        data = self.game.start({}, FixedRng(ANSWER))
        for leaked in ("best_attempts", "elapsed", "started_at", "hint", "word", "pvp"):
            self.assertNotIn(leaked, data)

    def test_restart_state_shape(self):
        fresh = self.game.restart({}, FixedRng(ANSWER), {})
        self.assertEqual(set(fresh), STATE_KEYS)
        self.assertEqual(fresh["answer"], ANSWER)
        self.assertEqual(fresh["guesses"], [])
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(fresh["outcome"], "")
        self.assertIs(fresh["hint_used"], False)
        self.assertEqual(fresh["seq"], 1)
        self.assertEqual(fresh["last_event"]["type"], "start")

    def test_restart_avoids_previous_public_answer(self):
        rng = FirstRng()
        fresh = self.game.restart({}, rng, {"answer": ANSWER})
        self.assertNotEqual(fresh["answer"], ANSWER)
        self.assertIn(fresh["answer"], VOCABULARY)
        self.assertEqual(len(rng.calls), 1)
        self.assertNotIn(ANSWER, rng.calls[0])
        self.assertEqual(len(rng.calls[0]), len(VOCABULARY) - 1)

    def test_restart_clears_previous_attempts_hint_and_outcome(self):
        data = new_data(ANSWER)
        self.game.hint(data)
        play_wrong(self.game, data, 3)
        play_win(self.game, data)
        previous_view = self.game.public(data)
        self.assertEqual(previous_view["answer"], ANSWER)
        fresh = self.game.restart({}, FirstRng(), previous_view)
        self.assertNotEqual(fresh["answer"], ANSWER)
        self.assertEqual(fresh["guesses"], [])
        self.assertFalse(fresh["hint_used"])
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(fresh["outcome"], "")
        self.assertEqual(fresh["seq"], 1)
        view = self.game.public(fresh)
        self.assertEqual(view["attempts"], 0)
        self.assertEqual(view["attempts_left"], MAX_ATTEMPTS)
        self.assertEqual(view["guesses"], [])
        self.assertNotIn("answer", view)
        self.assertNotIn("hint", view)

    def test_restart_from_stopped_view_has_no_old_answer_to_copy(self):
        data = new_data(ANSWER)
        self.game.concede(data)
        view = self.game.public(data)
        self.assertNotIn("answer", view)
        fresh = self.game.restart({}, FirstRng(), view)
        self.assertEqual(set(fresh), STATE_KEYS)
        self.assertIn(fresh["answer"], VOCABULARY)

    def test_restart_tolerates_non_dict_previous_views(self):
        for previous in (None, "", "garbage", [], 0, ["answer"], {"answer": 5},
                         {"answer": ["画蛇添足"]}, {"answer": NOT_A_WORD}):
            with self.subTest(previous=previous):
                fresh = self.game.restart({}, FirstRng(), previous)
                self.assertIn(fresh["answer"], VOCABULARY)
                self.assertEqual(fresh["status"], "playing")

    def test_restart_ignores_non_public_answer_fields(self):
        # A corrupt view may carry an answer key that is not an actual word;
        # only a valid vocabulary answer is used for repeat avoidance.
        rng = FirstRng()
        self.game.restart({}, rng, {"answer": NOT_A_WORD, "guesses": [{"guess": ANSWER}]})
        self.assertEqual(len(rng.calls[0]), len(VOCABULARY))

    def test_restart_never_repeats_previous_answer_in_random_play(self):
        rng = random.Random(2026)
        previous = ANSWER
        for _ in range(30):
            fresh = self.game.restart({}, rng, {"answer": previous})
            self.assertNotEqual(fresh["answer"], previous)
            self.assertIn(fresh["answer"], VOCABULARY)
            previous = fresh["answer"]

    def test_restart_ignores_config_and_previous_view_extras(self):
        fresh = self.game.restart({"unknown": 1}, FixedRng(ANSWER),
                                  {"answer": NOT_A_WORD, "attempts": 5, "hint": "x",
                                   "rules": {"hacked": True}, "best_attempts": 1})
        self.assertEqual(set(fresh), STATE_KEYS)
        self.assertEqual(fresh["answer"], ANSWER)
        self.assertEqual(fresh["guesses"], [])


# =========================================================================== #
# advance: valid guesses, attempts, wins and losses
# =========================================================================== #
class AdvanceTests(unittest.TestCase):
    def setUp(self):
        self.game = IdiomWordleGame()

    def test_valid_wrong_guess_consumes_one_attempt(self):
        data = new_data()
        turn = self.game.advance(data, WRONGS[0], NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertTrue(turn.generated)
        self.assertEqual(len(data["guesses"]), 1)
        self.assertEqual(data["guesses"][0]["guess"], WRONGS[0])
        self.assertEqual(data["guesses"][0]["marks"], ["absent"] * 4)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["outcome"], "")
        self.assertEqual(data["last_event"]["type"], "guess")
        self.assertEqual(data["last_event"]["attempt"], 1)
        view = self.game.public(data)
        self.assertEqual(view["attempts"], 1)
        self.assertEqual(view["attempts_left"], 5)
        self.assertEqual(len(view["guesses"]), 1)

    def test_attempts_increment_across_several_guesses(self):
        data = new_data()
        for index, word in enumerate(WRONGS[:5], start=1):
            turn = self.game.advance(data, word, NoRng())
            self.assertFalse(turn.finished)
            view = self.game.public(data)
            self.assertEqual(view["attempts"], index)
            self.assertEqual(view["attempts_left"], MAX_ATTEMPTS - index)

    def test_turn_text_reports_counts_and_remaining(self):
        data = new_data("一心一意")
        turn = self.game.advance(data, "万众一心", NoRng())
        self.assertIn("第 1 次猜测", turn.facts)
        self.assertIn("位置正确 1 个", turn.facts)
        self.assertIn("字对但位置不对 1 个", turn.facts)
        self.assertIn("还剩 5 次机会", turn.facts)
        self.assertNotIn("一心一意", turn.facts)

    def test_wrong_guess_turn_never_reveals_answer(self):
        data = new_data()
        for word in WRONGS[:5]:
            turn = self.game.advance(data, word, NoRng())
            with self.subTest(word=word):
                self.assertNotIn(ANSWER, turn.facts)

    def test_win_on_first_guess(self):
        data = new_data()
        turn = self.game.advance(data, ANSWER, NoRng())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(turn.feeling, "impressed")
        self.assertTrue(turn.generated)
        self.assertIn(ANSWER, turn.facts)
        self.assertEqual(data["status"], "finished")
        self.assertEqual(data["outcome"], "puzzle_win")
        self.assertEqual(len(data["guesses"]), 1)
        self.assertEqual(data["guesses"][0]["marks"], ["exact"] * 4)
        self.assertEqual(data["last_event"]["type"], "win")
        self.assertEqual(data["last_event"]["attempt"], 1)
        self.assertEqual(data["last_event"]["marks"], ["exact"] * 4)

    def test_win_after_several_wrong_guesses(self):
        data = new_data()
        play_wrong(self.game, data, 4)
        turn = self.game.advance(data, ANSWER, NoRng())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertIn("第 5 次", turn.facts)
        self.assertIn(ANSWER, turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["attempts"], 5)
        self.assertEqual(view["attempts_left"], 1)
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertEqual(view["last_event"]["type"], "win")
        self.assertEqual(view["last_event"]["attempt"], 5)

    def test_win_on_the_sixth_and_final_guess(self):
        data = new_data()
        play_wrong(self.game, data, 5)
        turn = self.game.advance(data, ANSWER, NoRng())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertIn("第 6 次", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["attempts"], MAX_ATTEMPTS)
        self.assertEqual(view["attempts_left"], 0)
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertEqual(view["answer"], ANSWER)
        self.assertEqual(view["guesses"][-1]["marks"], ["exact"] * 4)

    def test_fifth_wrong_guess_does_not_finish(self):
        data = new_data()
        play_wrong(self.game, data, 5)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["outcome"], "")
        view = self.game.public(data)
        self.assertEqual(view["attempts"], 5)
        self.assertEqual(view["attempts_left"], 1)
        self.assertNotIn("answer", view)
        self.assertEqual(view["next"], "human")

    def test_sixth_wrong_guess_is_puzzle_over(self):
        data = new_data()
        play_wrong(self.game, data, 5)
        turn = self.game.advance(data, WRONGS[5], NoRng())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_over")
        self.assertTrue(turn.generated)
        self.assertIn(ANSWER, turn.facts)
        self.assertIn("六次", turn.facts)
        self.assertEqual(data["status"], "finished")
        self.assertEqual(data["outcome"], "puzzle_over")
        self.assertEqual(data["last_event"]["type"], "lose")
        self.assertEqual(data["last_event"]["attempt"], 6)
        view = self.game.public(data)
        self.assertEqual(view["attempts"], 6)
        self.assertEqual(view["attempts_left"], 0)
        self.assertEqual(view["status"], "finished")
        self.assertEqual(view["outcome"], "puzzle_over")
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["answer"], ANSWER)

    def test_each_accepted_guess_is_counted_even_if_repeated_chars(self):
        data = new_data("一心一意")
        self.game.advance(data, "万众一心", NoRng())
        self.game.advance(data, "心口如一", NoRng())
        self.game.advance(data, "三心二意", NoRng())
        view = self.game.public(data)
        self.assertEqual(view["attempts"], 3)
        self.assertEqual(view["attempts_left"], 3)
        self.assertEqual([row["guess"] for row in view["guesses"]],
                         ["万众一心", "心口如一", "三心二意"])

    def test_history_marks_are_server_computed(self):
        data = new_data("一心一意")
        self.game.advance(data, "万众一心", NoRng())
        self.game.advance(data, "心口如一", NoRng())
        rows = self.game.public(data)["guesses"]
        self.assertEqual(rows[0]["marks"], ["absent", "absent", "exact", "present"])
        self.assertEqual(rows[1]["marks"], ["present", "absent", "absent", "present"])

    def test_json_payload_and_dict_payload_are_accepted(self):
        data = new_data()
        turn = self.game.advance(data, '{"guess": "守株待兔"}', NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual(data["guesses"][0]["guess"], "守株待兔")
        turn = self.game.advance(data, {"guess": "对牛弹琴"}, NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual(len(data["guesses"]), 2)

    def test_payload_variants_are_normalised(self):
        data = new_data()
        turn = self.game.advance(data, " 「守 株 待 兔」。 ", NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual(data["guesses"][0]["guess"], "守株待兔")

    def test_rng_is_not_consumed_by_any_advance(self):
        data = new_data("一心一意")
        self.game.advance(data, WRONGS[0], NoRng())
        self.game.advance(data, "三心二意", NoRng())
        row = self.game.public(data)["guesses"][1]
        self.assertEqual(row["marks"], ["absent", "exact", "absent", "exact"])

    def test_duplicate_guess_is_rejected_without_consuming_attempt(self):
        data = new_data()
        self.game.advance(data, WRONGS[0], NoRng())
        before = copy.deepcopy(data)
        turn = self.game.advance(data, WRONGS[0], NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertIn("已经猜过", turn.facts)
        self.assertIn("不计次数", turn.facts)
        self.assertEqual(data, before)
        view = self.game.public(data)
        self.assertEqual(view["attempts"], 1)
        self.assertEqual(len(view["guesses"]), 1)

    def test_duplicate_after_normalisation_is_rejected(self):
        data = new_data()
        self.game.advance(data, WRONGS[0], NoRng())
        before = copy.deepcopy(data)
        turn = self.game.advance(data, '{"guess": "守株待兔"}', NoRng())
        self.assertFalse(turn.finished)
        self.assertIn("已经猜过", turn.facts)
        self.assertEqual(data, before)

    def test_duplicate_detection_does_not_depend_on_mark_freshness(self):
        data = new_data()
        self.game.advance(data, "万众一心", NoRng())  # not duplicate of ANSWER
        before = copy.deepcopy(data)
        turn = self.game.advance(data, "万众一心", NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)

    def test_duplicate_of_the_winning_word_after_finish_is_terminal_not_counted(self):
        data = new_data()
        self.game.advance(data, ANSWER, NoRng())
        before = copy.deepcopy(data)
        turn = self.game.advance(data, ANSWER, NoRng())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data, before)

    def test_duplicate_of_previous_wrong_guess_in_a_long_game(self):
        data = new_data()
        play_wrong(self.game, data, 3)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, WRONGS[1], NoRng())
        self.assertFalse(turn.finished)
        self.assertIn("已经猜过", turn.facts)
        self.assertEqual(data, before)
        self.assertEqual(self.game.public(data)["attempts"], 3)

    def test_public_view_does_not_mutate_data(self):
        data = new_data()
        before = copy.deepcopy(data)
        view = self.game.public(data)
        view["guesses"].append({"guess": "x"})
        view["rules"]["summary"] = "hacked"
        view["status"] = "hacked"
        self.assertEqual(data, before)


# =========================================================================== #
# Invalid inputs never touch state or RNG
# =========================================================================== #
class InvalidInputTests(unittest.TestCase):
    def setUp(self):
        self.game = IdiomWordleGame()

    BAD_INPUTS = (
        "", "   ", "画蛇添", "画蛇添足啦", "word", "画蛇a足", "画蛇1足", "画、蛇添足",
        "😀😀😀😀", "子丑寅卯", "龘龘龘龘", '{"guess": "守株待兔"', '["守株待兔"]',
        '{"word": "守株待兔"}', '{"guess": 42}', '{"guess": ["守株待兔"]}',
        '{"guess": ""}', None, 1234, ["画", "蛇", "添", "足"], {"guess": 5}, {},
        "一" * (MAX_PAYLOAD_LENGTH + 1),
    )

    def test_each_bad_input_returns_friendly_turn_without_mutation(self):
        data = new_data()
        before = copy.deepcopy(data)
        for payload in self.BAD_INPUTS:
            with self.subTest(payload=payload):
                turn = self.game.advance(data, payload, NoRng())
                self.assertFalse(turn.finished)
                self.assertEqual(turn.outcome, "")
                self.assertTrue(turn.facts.strip())
                self.assertIn("不计次数", turn.facts)
                self.assertNotIn(ANSWER, turn.facts)
                self.assertEqual(data, before)

    def test_non_word_is_rejected_without_mutation(self):
        data = new_data()
        before = copy.deepcopy(data)
        turn = self.game.advance(data, NOT_A_WORD, NoRng())
        self.assertFalse(turn.finished)
        self.assertIn("不在本局词库", turn.facts)
        self.assertNotIn("answer", self.game.public(data))
        self.assertEqual(data, before)

    def test_bad_inputs_after_one_guess_leave_history_untouched(self):
        data = new_data()
        self.game.advance(data, WRONGS[0], NoRng())
        before = copy.deepcopy(data)
        for payload in ("", "画蛇添", NOT_A_WORD, "{oops"):
            with self.subTest(payload=payload):
                turn = self.game.advance(data, payload, NoRng())
                self.assertFalse(turn.finished)
                self.assertEqual(data, before)
        self.assertEqual(self.game.public(data)["attempts"], 1)

    def test_bad_input_does_not_update_seq_or_last_event(self):
        data = new_data()
        before = copy.deepcopy(data)
        self.game.advance(data, "画蛇添", NoRng())
        self.assertEqual(data["seq"], before["seq"])
        self.assertEqual(data["last_event"], before["last_event"])

    def test_bad_input_at_last_chance_does_not_end_game(self):
        data = new_data()
        play_wrong(self.game, data, 5)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, "画蛇添", NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        view = self.game.public(data)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["attempts"], 5)
        self.assertEqual(view["attempts_left"], 1)
        self.assertNotIn("answer", view)

    def test_non_word_at_last_chance_does_not_end_game(self):
        data = new_data()
        play_wrong(self.game, data, 5)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, NOT_A_WORD, NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertNotIn("answer", self.game.public(data))

    def test_duplicate_at_last_chance_does_not_end_game(self):
        data = new_data()
        play_wrong(self.game, data, 5)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, WRONGS[0], NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertEqual(self.game.public(data)["status"], "playing")


# =========================================================================== #
# Terminal guards
# =========================================================================== #
class TerminalGuardTests(unittest.TestCase):
    def setUp(self):
        self.game = IdiomWordleGame()
        self.won = new_data()
        play_wrong(self.game, self.won, 2)
        play_win(self.game, self.won)
        self.lost = new_data()
        play_wrong(self.game, self.lost, 6)

    def test_advance_after_win_is_noop_and_keeps_outcome(self):
        before = copy.deepcopy(self.won)
        turn = self.game.advance(self.won, "守株待兔", NoRng())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertIn(ANSWER, turn.facts)
        self.assertEqual(self.won, before)

    def test_advance_after_loss_is_noop_and_keeps_outcome(self):
        before = copy.deepcopy(self.lost)
        turn = self.game.advance(self.lost, "守株待兔", NoRng())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_over")
        self.assertIn(ANSWER, turn.facts)
        self.assertEqual(self.lost, before)

    def test_advance_after_stop_is_noop_and_keeps_outcome(self):
        data = new_data()
        self.game.concede(data)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, "守株待兔", NoRng())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertNotIn(ANSWER, turn.facts)
        self.assertEqual(data, before)

    def test_concede_after_win_does_not_overwrite_result(self):
        before = copy.deepcopy(self.won)
        turn = self.game.concede(self.won)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(self.won, before)

    def test_concede_after_loss_does_not_overwrite_result(self):
        before = copy.deepcopy(self.lost)
        turn = self.game.concede(self.lost)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_over")
        self.assertEqual(self.lost, before)

    def test_concede_twice_is_idempotent(self):
        data = new_data()
        self.game.concede(data)
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data, before)

    def test_concede_sets_stopped_without_reveal(self):
        data = new_data()
        self.game.hint(data)
        play_wrong(self.game, data, 2)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertTrue(turn.generated)
        self.assertEqual(turn.feeling, "relaxed")
        self.assertNotIn(ANSWER, turn.facts)
        self.assertEqual(data["status"], "finished")
        self.assertEqual(data["outcome"], "stopped")
        self.assertEqual(data["last_event"]["type"], "concede")
        self.assertEqual(len(data["guesses"]), 2)
        view = self.game.public(data)
        self.assertEqual(view["status"], "finished")
        self.assertTrue(view["finished"])
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["attempts"], 2)
        self.assertEqual(view["attempts_left"], 4)
        self.assertNotIn("answer", view)
        self.assertNotIn("hint", view)

    def test_concede_from_fresh_state_does_not_create_a_win(self):
        data = new_data()
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        view = self.game.public(data)
        self.assertEqual(view["attempts"], 0)
        self.assertEqual(view["guesses"], [])
        self.assertNotIn("answer", view)

    def test_concede_on_corrupt_finished_state_is_safe(self):
        data = {"answer": ANSWER, "guesses": "bad", "status": "finished", "outcome": "weird"}
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data, before)
        self.assertNotIn(ANSWER, turn.facts)

    def test_stopped_view_never_serialises_answer(self):
        data = new_data()
        self.game.concede(data)
        view = self.game.public(data)
        serialized = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("answer", view)
        self.assertNotIn(ANSWER, serialized)
        for other in VOCABULARY:
            if other != ANSWER:
                self.assertNotIn(other, serialized)

    def test_outcome_cannot_flip_when_advance_or_concede_is_called_again(self):
        for data, expected in ((self.won, "puzzle_win"), (self.lost, "puzzle_over")):
            before = copy.deepcopy(data)
            self.game.advance(data, "守株待兔", NoRng())
            self.game.concede(data)
            self.game.advance(data, WRONGS[0], NoRng())
            self.assertEqual(data, before)
            self.assertEqual(self.game.public(data)["outcome"], expected)


# =========================================================================== #
# Hint
# =========================================================================== #
class HintTests(unittest.TestCase):
    def setUp(self):
        self.game = IdiomWordleGame()

    def test_hint_reveals_fixed_second_character(self):
        data = new_data()
        turn = self.game.hint(data)
        line = f"答案的第 {HINT_POSITION} 个字是「{ANSWER[1]}」。"
        self.assertIn(line, turn.facts)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(self.game.public(data)["hint"], line)

    def test_hint_does_not_reveal_the_whole_answer(self):
        data = new_data()
        turn = self.game.hint(data)
        self.assertNotIn(ANSWER, turn.facts)
        self.assertNotIn(ANSWER, self.game.public(data)["hint"])
        for other in VOCABULARY:
            with self.subTest(other=other):
                self.assertNotIn(other, turn.facts)
                break

    def test_hint_does_not_consume_attempt_or_touch_history(self):
        data = new_data()
        play_wrong(self.game, data, 2)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        self.assertEqual(data["guesses"], before["guesses"])
        self.assertEqual(data["attempts"] if "attempts" in data else len(data["guesses"]), 2)
        self.assertEqual(len(data["guesses"]), 2)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["outcome"], "")
        self.assertEqual(data["seq"], before["seq"])
        self.assertEqual(data["last_event"], before["last_event"])
        self.assertEqual(data["answer"], before["answer"])
        self.assertEqual(self.game.public(data)["attempts"], 2)
        self.assertEqual(self.game.public(data)["attempts_left"], 4)

    def test_only_the_hint_used_flag_changes(self):
        data = new_data()
        before = copy.deepcopy(data)
        self.game.hint(data)
        changed = {key for key in set(before) | set(data) if before.get(key) != data.get(key)}
        self.assertEqual(changed, {"hint_used"})
        self.assertIs(data["hint_used"], True)

    def test_repeated_hint_is_stable_and_idempotent(self):
        data = new_data()
        first = self.game.hint(data)
        after_first = copy.deepcopy(data)
        second = self.game.hint(data)
        self.assertEqual(first.facts, second.facts)
        self.assertEqual(data, after_first)
        self.assertEqual(self.game.public(data)["hint"], self.game.public(data)["hint"])

    def test_repeated_hint_does_not_reveal_additional_positions(self):
        data = new_data()
        for _ in range(5):
            turn = self.game.hint(data)
            self.assertIn(f"第 {HINT_POSITION} 个字", turn.facts)
        public = self.game.public(data)
        self.assertEqual(public["hint"].count("「"), 1)
        self.assertEqual(public["hint"].count("」"), 1)
        self.assertNotIn(ANSWER, turn.facts)

    def test_hint_after_guesses_keeps_progress(self):
        data = new_data("一心一意")
        self.game.advance(data, "万众一心", NoRng())
        turn = self.game.hint(data)
        self.assertIn("「心」", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["attempts"], 1)
        self.assertEqual(view["guesses"][0]["guess"], "万众一心")
        self.assertIn("hint", view)
        self.assertEqual(view["next"], "human")
        self.assertFalse(view["finished"])

    def test_hint_survives_a_later_wrong_guess_while_playing(self):
        data = new_data()
        self.game.hint(data)
        self.game.advance(data, WRONGS[0], NoRng())
        view = self.game.public(data)
        self.assertEqual(view["hint"], f"答案的第 {HINT_POSITION} 个字是「{ANSWER[1]}」。")
        self.assertNotIn("answer", view)

    def test_hint_before_win_disappears_after_win(self):
        data = new_data()
        self.game.hint(data)
        play_win(self.game, data)
        view = self.game.public(data)
        self.assertNotIn("hint", view)
        self.assertEqual(view["answer"], ANSWER)

    def test_hint_before_loss_disappears_after_loss(self):
        data = new_data()
        self.game.hint(data)
        play_wrong(self.game, data, 6)
        view = self.game.public(data)
        self.assertNotIn("hint", view)
        self.assertEqual(view["answer"], ANSWER)

    def test_hint_after_win_is_safe_noop(self):
        data = new_data()
        play_win(self.game, data)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertNotIn(ANSWER, turn.facts)

    def test_hint_after_loss_is_safe_noop(self):
        data = new_data()
        play_wrong(self.game, data, 6)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertNotIn(ANSWER, turn.facts)

    def test_hint_after_stop_is_safe_and_never_reveals(self):
        data = new_data()
        self.game.concede(data)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertNotIn(ANSWER, turn.facts)
        self.assertNotIn("hint", self.game.public(data))

    def test_hint_on_corrupt_data_is_safe(self):
        for bad in (None, "x", [], {"status": "playing"}, {"answer": 5},
                    {"answer": "bad", "status": "playing"},
                    {"answer": ANSWER, "status": "finished", "outcome": "weird"}):
            with self.subTest(bad=bad):
                if isinstance(bad, dict):
                    before = copy.deepcopy(bad)
                turn = self.game.hint(bad)
                self.assertTrue(turn.facts)
                self.assertNotIn(ANSWER, turn.facts)
                if isinstance(bad, dict):
                    self.assertEqual(bad, before)

    def test_hint_is_deterministic_for_every_answer(self):
        for word in VOCABULARY:
            with self.subTest(word=word):
                data = new_data(word)
                turn = self.game.hint(data)
                line = f"答案的第 {HINT_POSITION} 个字是「{word[HINT_POSITION - 1]}」。"
                self.assertIn(line, turn.facts)
                self.assertNotIn(word, turn.facts)
                self.assertEqual(self.game.public(data)["hint"], line)

    def test_hint_does_not_touch_rng(self):
        data = new_data()
        # hint() does not even take an rng parameter; calling it in a loop with
        # a strict NoRng around every other call must be enough to prove no
        # indirect rng use is possible through the state.
        self.game.hint(data)
        before = copy.deepcopy(data)
        self.game.hint(data)
        self.assertEqual(data, before)
        self.assertEqual(len(inspect.signature(self.game.hint).parameters), 1)

    def test_restart_after_hint_resets_hint(self):
        data = new_data()
        self.game.hint(data)
        fresh = self.game.restart({}, FirstRng(), self.game.public(data))
        self.assertIs(fresh["hint_used"], False)
        self.assertNotIn("hint", self.game.public(fresh))


# =========================================================================== #
# Public view redaction and allowlist
# =========================================================================== #
class PublicViewTests(unittest.TestCase):
    def setUp(self):
        self.game = IdiomWordleGame()

    def test_fresh_public_view_has_expected_fields(self):
        data = new_data()
        view = self.game.public(data)
        self.assertEqual(set(view), REVEAL_KEYS)
        self.assertEqual(view["length"], 4)
        self.assertEqual(view["max_attempts"], 6)
        self.assertEqual(view["attempts"], 0)
        self.assertEqual(view["attempts_left"], 6)
        self.assertEqual(view["guesses"], [])
        self.assertEqual(view["status"], "playing")
        self.assertIs(view["finished"], False)
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["last_event"], {"seq": 1, "type": "start"})
        self.assertEqual(set(view["rules"]), {"length", "max_attempts", "vocabulary_size",
                                              "marks", "legend", "summary"})
        self.assertEqual(view["rules"]["vocabulary_size"], 961)

    def test_fresh_public_view_has_no_answer_or_hint(self):
        view = self.game.public(new_data())
        self.assertNotIn("answer", view)
        self.assertNotIn("hint", view)
        serialized = json.dumps(view, ensure_ascii=False)
        self.assertNotIn(ANSWER, serialized)
        for other in VOCABULARY:
            if other != ANSWER:
                self.assertNotIn(other, serialized)

    def test_internal_private_fields_never_leak(self):
        data = new_data()
        data["word"] = "内部词"
        data["secret"] = "hidden"
        data["ai_debug"] = {"nodes": 99}
        self.game.hint(data)
        play_wrong(self.game, data, 2)
        view = self.game.public(data)
        self.assertEqual(set(view), REVEAL_KEYS | {"hint"})
        for forbidden in ("word", "secret", "ai_debug", "hint_used", "seq", "data", "last_reply"):
            self.assertNotIn(forbidden, view)
        serialized = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("内部词", serialized)
        self.assertNotIn("hidden", serialized)
        self.assertNotIn("ai_debug", serialized)

    def test_public_view_returns_copies(self):
        data = new_data()
        view = self.game.public(data)
        view["rules"]["marks"]["exact"] = "hacked"
        view["rules"]["summary"] = "hacked"
        fresh = self.game.public(data)
        self.assertEqual(fresh["rules"]["marks"]["exact"], "位置和字都正确")
        self.assertNotEqual(fresh["rules"]["summary"], "hacked")

    def test_guess_row_shape(self):
        data = new_data("一心一意")
        self.game.advance(data, "万众一心", NoRng())
        row = self.game.public(data)["guesses"][0]
        self.assertEqual(set(row), GUESS_KEYS)
        self.assertEqual(row["attempt"], 1)
        self.assertEqual(row["guess"], "万众一心")
        self.assertEqual(row["marks"], ["absent", "absent", "exact", "present"])
        self.assertEqual(row["result"], row["marks"])
        self.assertEqual(row["labels"], [MARK_LABELS[mark] for mark in row["marks"]])
        self.assertEqual(len(row["characters"]), 4)
        self.assertEqual([item["char"] for item in row["characters"]], list("万众一心"))
        self.assertEqual([item["state"] for item in row["characters"]], row["marks"])
        self.assertEqual([item["label"] for item in row["characters"]], row["labels"])

    def test_labels_are_chinese_copy(self):
        data = new_data("一心一意")
        self.game.advance(data, "万众一心", NoRng())
        labels = self.game.public(data)["guesses"][0]["labels"]
        self.assertEqual(labels, ["答案里没有这个字", "答案里没有这个字",
                                  "位置和字都正确", "字对但位置不对"])
        self.assertTrue(all(isinstance(label, str) and label for label in labels))

    def test_public_view_never_contains_answer_while_playing(self):
        data = new_data()
        self.assertEqual(self.game.public(data)["outcome"], "")
        self.assertNotIn("answer", self.game.public(data))
        self.game.hint(data)
        self.assertNotIn("answer", self.game.public(data))
        for index, word in enumerate(WRONGS[:5]):
            turn = self.game.advance(data, word, NoRng())
            self.assertFalse(turn.finished)
            view = self.game.public(data)
            self.assertNotIn("answer", view)
            self.assertNotIn(ANSWER, json.dumps(view, ensure_ascii=False))
            self.assertEqual(view["attempts"], index + 1)

    def test_hint_field_only_after_hint_while_playing(self):
        data = new_data()
        self.assertNotIn("hint", self.game.public(data))
        self.game.hint(data)
        self.assertIn("hint", self.game.public(data))
        self.game.advance(data, WRONGS[0], NoRng())
        self.assertIn("hint", self.game.public(data))

    def test_win_public_view_reveals_answer(self):
        data = new_data()
        play_win(self.game, data)
        view = self.game.public(data)
        self.assertEqual(set(view), REVEAL_KEYS | {"answer"})
        self.assertEqual(view["answer"], ANSWER)
        self.assertEqual(view["status"], "finished")
        self.assertIs(view["finished"], True)
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertEqual(view["next"], "finished")
        self.assertNotIn("hint", view)
        self.assertEqual(view["last_event"]["type"], "win")
        self.assertNotIn(ANSWER, json.dumps(view["last_event"], ensure_ascii=False))

    def test_loss_public_view_reveals_answer(self):
        data = new_data()
        play_wrong(self.game, data, 6)
        view = self.game.public(data)
        self.assertEqual(set(view), REVEAL_KEYS | {"answer"})
        self.assertEqual(view["answer"], ANSWER)
        self.assertEqual(view["outcome"], "puzzle_over")
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["attempts"], 6)
        self.assertEqual(view["attempts_left"], 0)
        self.assertEqual(view["last_event"]["type"], "lose")

    def test_stopped_public_view_never_reveals_answer(self):
        data = new_data()
        play_wrong(self.game, data, 2)
        self.game.concede(data)
        view = self.game.public(data)
        self.assertEqual(set(view), REVEAL_KEYS)
        self.assertEqual(view["status"], "finished")
        self.assertIs(view["finished"], True)
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["next"], "finished")
        self.assertNotIn("answer", view)
        self.assertNotIn("hint", view)
        self.assertNotIn(ANSWER, json.dumps(view, ensure_ascii=False))

    def test_answer_appears_for_every_vocabulary_word_on_win(self):
        for word in VOCABULARY:
            with self.subTest(word=word):
                data = new_data(word)
                play_win(self.game, data)
                self.assertEqual(self.game.public(data)["answer"], word)

    def test_public_view_with_unknown_viewer_is_still_safe(self):
        data = new_data()
        for viewer in ("human", "ai", "spectator", None):
            view = self.game.public(data, viewer=viewer)
            self.assertNotIn("answer", view)

    def test_next_is_never_ai(self):
        data = new_data()
        self.assertEqual(self.game.public(data)["next"], "human")
        self.game.hint(data)
        self.assertEqual(self.game.public(data)["next"], "human")
        play_win(self.game, data)
        self.assertEqual(self.game.public(data)["next"], "finished")

    def test_public_view_has_no_pvp_or_ai_hooks(self):
        view = self.game.public(new_data())
        for forbidden in ("pvp", "seat_names", "seats", "my_turn", "ai_due"):
            self.assertNotIn(forbidden, view)

    def test_public_view_has_no_timer_or_bests(self):
        for stage in (new_data(), play_wrong(self.game, new_data(), 2),
                      play_win(self.game, new_data())):
            view = self.game.public(stage)
            for forbidden in ("started_at", "elapsed", "best_attempts", "best", "timer"):
                self.assertNotIn(forbidden, view)

    def test_all_vocabulary_answers_are_hidden_before_a_guess(self):
        for word in VOCABULARY:
            with self.subTest(word=word):
                view = self.game.public(new_data(word))
                self.assertNotIn("answer", view)
                self.assertNotIn(word, json.dumps(view, ensure_ascii=False))

    def test_all_vocabulary_answers_are_hidden_when_hinted(self):
        for word in VOCABULARY:
            with self.subTest(word=word):
                data = new_data(word)
                self.game.hint(data)
                view = self.game.public(data)
                self.assertNotIn("answer", view)
                self.assertNotIn(word, json.dumps(view, ensure_ascii=False))

    def test_stopped_hides_answer_for_every_vocabulary_word(self):
        for word in VOCABULARY:
            with self.subTest(word=word):
                data = new_data(word)
                self.game.hint(data)
                self.game.concede(data)
                view = self.game.public(data)
                self.assertNotIn("answer", view)
                self.assertNotIn(word, json.dumps(view, ensure_ascii=False))


# =========================================================================== #
# Corrupted / hand-edited state fallback
# =========================================================================== #
class CorruptStateTests(unittest.TestCase):
    def setUp(self):
        self.game = IdiomWordleGame()

    def test_public_on_non_dict_values_is_a_safe_empty_view(self):
        for bad in (None, "", "garbage", [], 42, True):
            with self.subTest(bad=bad):
                view = self.game.public(bad)
                self.assertEqual(view["attempts"], 0)
                self.assertEqual(view["attempts_left"], 6)
                self.assertEqual(view["guesses"], [])
                self.assertEqual(view["status"], "playing")
                self.assertNotIn("answer", view)
                self.assertIsNone(view["last_event"])

    def test_public_without_answer_does_not_crash_or_reveal(self):
        for data in ({}, {"guesses": []}, {"answer": 5}, {"answer": "bad"},
                     {"answer": "画蛇", "status": "finished", "outcome": "puzzle_win"}):
            with self.subTest(data=data):
                view = self.game.public(data)
                self.assertNotIn("answer", view)
                self.assertEqual(view["attempts"], 0)

    def test_unknown_status_degrades_to_playing(self):
        view = self.game.public({"answer": ANSWER, "status": "weird", "outcome": "puzzle_win"})
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["outcome"], "")
        self.assertNotIn("answer", view)

    def test_unknown_outcome_never_reveals_answer(self):
        for outcome in ("", "weird", "user_won", "bot_won", None, 1, ["puzzle_win"]):
            with self.subTest(outcome=outcome):
                view = self.game.public({"answer": ANSWER, "status": "finished", "outcome": outcome})
                self.assertEqual(view["status"], "finished")
                self.assertIs(view["finished"], True)
                self.assertEqual(view["outcome"], "")
                self.assertNotIn("answer", view)

    def test_playing_status_ignores_stale_finished_outcome(self):
        view = self.game.public({"answer": ANSWER, "status": "playing", "outcome": "puzzle_win"})
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["outcome"], "")
        self.assertNotIn("answer", view)

    def test_stopped_with_answer_in_state_still_hides_it(self):
        view = self.game.public({"answer": ANSWER, "status": "finished", "outcome": "stopped"})
        self.assertEqual(view["outcome"], "stopped")
        self.assertNotIn("answer", view)

    def test_malformed_guesses_are_skipped(self):
        data = {
            "answer": ANSWER, "status": "playing", "outcome": "", "seq": 9,
            "guesses": [
                {"guess": "画蛇添足", "marks": ["exact"] * 4},
                "not-a-dict",
                {"guess": "画蛇", "marks": ["exact"] * 4},
                {"guess": "守株待兔", "marks": ["bogus", "absent", "absent", "absent"]},
                {"guess": "对牛弹琴", "marks": ["absent", "absent", "absent"]},
                {"guess": "三心二意", "marks": ["absent"] * 4},
                {"guess": 123, "marks": ["absent"] * 4},
                {"guess": "风花雪月", "result": ["present", "present", "present", "present"]},
            ],
            "last_event": {"seq": 3, "type": "guess", "attempt": 2, "marks": ["absent"] * 4,
                           "answer": "should-not-leak", "word": "hidden"},
        }
        view = self.game.public(data)
        self.assertEqual([row["guess"] for row in view["guesses"]], ["画蛇添足", "三心二意", "风花雪月"])
        self.assertEqual(view["attempts"], 3)
        self.assertEqual(view["attempts_left"], 3)
        self.assertEqual(view["guesses"][1]["marks"], ["absent"] * 4)
        self.assertEqual(view["guesses"][2]["marks"], ["present"] * 4)
        event = view["last_event"]
        self.assertEqual(event, {"seq": 3, "type": "guess", "attempt": 2, "marks": ["absent"] * 4})
        self.assertNotIn("should-not-leak", json.dumps(view, ensure_ascii=False))
        self.assertNotIn("hidden", json.dumps(view, ensure_ascii=False))

    def test_malformed_last_event_is_dropped(self):
        for event in ("x", {"type": "weird"}, {"seq": -1, "type": "guess", "attempt": 99},
                      {"type": "guess", "marks": ["bogus"] * 4}, {"type": "win", "answer": ANSWER}):
            with self.subTest(event=event):
                data = {"answer": ANSWER, "status": "playing", "last_event": event}
                view = self.game.public(data)
                self.assertNotIn(ANSWER, json.dumps(view["last_event"], ensure_ascii=False))
                if isinstance(event, dict) and event.get("type") in {"guess", "win", "lose"}:
                    self.assertIn(view["last_event"]["type"], {"guess", "win", "lose"})
                else:
                    self.assertIsNone(view["last_event"])

    def test_history_is_capped_at_six(self):
        rows = [{"guess": word, "marks": ["absent"] * 4} for word in WRONGS[:8]]
        data = {"answer": ANSWER, "status": "playing", "outcome": "", "guesses": rows}
        view = self.game.public(data)
        self.assertEqual(view["attempts"], 6)
        self.assertEqual(view["attempts_left"], 0)
        self.assertEqual(len(view["guesses"]), 6)
        self.assertNotIn("answer", view)

    def test_hint_used_must_be_exactly_true(self):
        for value in (1, "true", [True], {"x": 1}):
            with self.subTest(value=value):
                data = new_data()
                data["hint_used"] = value
                self.assertNotIn("hint", self.game.public(data))

    def test_public_ignores_extra_private_keys_and_sequences(self):
        data = new_data()
        data["seq"] = "bad"
        data["answer2"] = "hidden"
        data["rng_state"] = [1, 2, 3]
        view = self.game.public(data)
        self.assertEqual(set(view), REVEAL_KEYS)
        self.assertNotIn("hidden", json.dumps(view, ensure_ascii=False))

    def test_advance_on_non_dict_does_not_crash(self):
        for bad in (None, "x", [], 5):
            with self.subTest(bad=bad):
                turn = self.game.advance(bad, "守株待兔", NoRng())
                self.assertFalse(turn.finished)
                self.assertTrue(turn.facts)
                self.assertNotIn(ANSWER, turn.facts)

    def test_advance_without_valid_answer_is_rejected(self):
        for answer in ("", "bad", None, 42, "画蛇"):
            with self.subTest(answer=answer):
                data = {"answer": answer, "guesses": [], "status": "playing"}
                before = copy.deepcopy(data)
                turn = self.game.advance(data, "守株待兔", NoRng())
                self.assertFalse(turn.finished)
                self.assertEqual(data, before)
                if isinstance(answer, str) and answer:
                    self.assertNotIn(answer, turn.facts)

    def test_advance_with_finished_and_invalid_outcome_is_a_noop(self):
        data = {"answer": ANSWER, "guesses": [], "status": "finished", "outcome": "weird"}
        before = copy.deepcopy(data)
        turn = self.game.advance(data, "守株待兔", NoRng())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data, before)
        self.assertNotIn(ANSWER, turn.facts)

    def test_advance_repairs_partially_corrupt_history(self):
        data = new_data()
        data["guesses"] = [
            {"guess": "bad"},
            {"guess": WRONGS[0], "marks": ["exact", "absent", "absent", "absent"]},
            "junk",
        ]
        turn = self.game.advance(data, WRONGS[1], NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual([row["guess"] for row in data["guesses"]], [WRONGS[0], WRONGS[1]])
        self.assertEqual(data["guesses"][0]["marks"], ["exact", "absent", "absent", "absent"])
        view = self.game.public(data)
        self.assertEqual(view["attempts"], 2)
        self.assertEqual(view["attempts_left"], 4)

    def test_advance_with_full_corrupt_history_refuses_to_start_a_seventh_guess(self):
        data = {"answer": ANSWER, "status": "playing", "outcome": "",
                "guesses": [{"guess": word, "marks": ["absent"] * 4} for word in WRONGS[:6]]}
        before = copy.deepcopy(data)
        turn = self.game.advance(data, ANSWER, NoRng())
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertTrue(turn.facts)

    def test_advance_duplicate_detection_ignores_invalid_rows(self):
        data = new_data()
        data["guesses"] = [{"guess": WRONGS[0], "marks": ["bogus"] * 4}]
        # The corrupt row is dropped, so this word is not counted as a prior guess.
        self.game.advance(data, WRONGS[0], NoRng())
        self.assertEqual(data["guesses"][0]["guess"], WRONGS[0])
        self.assertEqual(self.game.public(data)["attempts"], 1)

    def test_concede_on_non_dict_is_safe(self):
        for bad in (None, "x", [], 5):
            with self.subTest(bad=bad):
                turn = self.game.concede(bad)
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "stopped")
                self.assertNotIn(ANSWER, turn.facts)

    def test_public_with_bad_seq_still_uses_safe_event(self):
        data = new_data()
        data["seq"] = "not-an-int"
        data["last_event"] = {"seq": 99, "type": "concede", "answer": ANSWER, "word": "hidden"}
        view = self.game.public(data)
        self.assertEqual(view["last_event"], {"seq": 99, "type": "concede"})
        self.assertNotIn(ANSWER, json.dumps(view, ensure_ascii=False))


# =========================================================================== #
# opening / instructions / describe_action / scene_details
# =========================================================================== #
class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.game = IdiomWordleGame()

    def test_opening_mentions_the_basics(self):
        turn = self.game.opening(new_data())
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        for token in ("成语密语", "四字成语", "6 次机会", "Enter", "提交", "提示"):
            with self.subTest(token=token):
                self.assertIn(token, turn.facts)

    def test_opening_never_contains_any_answer(self):
        turn = self.game.opening(new_data())
        for word in VOCABULARY:
            with self.subTest(word=word):
                self.assertNotIn(word, turn.facts)

    def test_instructions_cover_rules_and_protocol(self):
        text = self.game.instructions(new_data())
        for token in ("961", "四个汉字", "exact", "present", "absent", "puzzle_win",
                      "puzzle_over", "stopped", "hint", "restart", "api.move", "answer",
                      "next", "attempts_left"):
            with self.subTest(token=token):
                self.assertIn(token, text)

    def test_instructions_never_contain_any_answer(self):
        text = self.game.instructions(new_data())
        for word in VOCABULARY:
            with self.subTest(word=word):
                self.assertNotIn(word, text)

    def test_instructions_do_not_use_state_secret_as_template(self):
        data = new_data()
        data["answer"] = "错误秘密"
        self.assertNotIn("错误秘密", self.game.instructions(data))

    def test_describe_action_for_valid_word(self):
        text = self.game.describe_action(new_data(), "守株待兔")
        self.assertIn("守株待兔", text)
        self.assertNotIn(ANSWER, text)

    def test_describe_action_for_json_payload(self):
        text = self.game.describe_action(new_data(), '{"guess":"守株待兔"}')
        self.assertIn("守株待兔", text)

    def test_describe_action_for_dict_payload(self):
        text = self.game.describe_action(new_data(), {"guess": "守株待兔"})
        self.assertIn("守株待兔", text)

    def test_describe_action_for_invalid_input_is_generic(self):
        for payload in ("", "守株", "word", "{bad", None, 42, "答案就是" + ANSWER, "a" * 500):
            with self.subTest(payload=payload):
                text = self.game.describe_action(new_data(), payload)
                self.assertTrue(text)
                self.assertNotIn(ANSWER, text)

    def test_describe_action_does_not_leak_answer_on_corrupt_data(self):
        text = self.game.describe_action(None, "守株待兔")
        self.assertIn("守株待兔", text)
        self.assertNotIn(ANSWER, text)

    def test_scene_details_returns_none_for_empty_views(self):
        for bad in (None, "", [], {}):
            self.assertIsNone(self.game.scene_details(bad))

    def test_scene_details_playing_view_has_no_answer(self):
        data = new_data()
        self.game.hint(data)
        self.game.advance(data, WRONGS[0], NoRng())
        view = self.game.public(data)
        scene = self.game.scene_details(view)
        self.assertEqual(scene["status"], "playing")
        self.assertEqual(scene["progress"], "进行中")
        self.assertEqual(scene["attempts"], 1)
        self.assertEqual(scene["attempts_left"], 5)
        self.assertTrue(scene["hint"])
        self.assertNotIn("answer", scene)
        serialized = json.dumps(scene, ensure_ascii=False)
        self.assertNotIn(ANSWER, serialized)

    def test_scene_details_fresh_view(self):
        scene = self.game.scene_details(self.game.public(new_data()))
        self.assertEqual(scene["attempts"], 0)
        self.assertEqual(scene["attempts_left"], 6)
        self.assertEqual(scene["last_result"], "刚刚开局，还没有猜测")
        self.assertEqual(scene["last_guess"], "")

    def test_scene_details_after_wrong_guess_describes_marks(self):
        data = new_data("一心一意")
        self.game.advance(data, "万众一心", NoRng())
        scene = self.game.scene_details(self.game.public(data))
        self.assertEqual(scene["last_guess"], "万众一心")
        self.assertIn("位置正确 1 个", scene["last_result"])
        self.assertIn("字对位置不对 1 个", scene["last_result"])
        self.assertNotIn("一心一意", json.dumps(scene, ensure_ascii=False))

    def test_scene_details_win_has_no_answer_field(self):
        data = new_data()
        play_win(self.game, data)
        scene = self.game.scene_details(self.game.public(data))
        self.assertEqual(scene["status"], "finished")
        self.assertEqual(scene["outcome"], "puzzle_win")
        self.assertEqual(scene["progress"], "已猜中")
        self.assertNotIn("answer", scene)
        self.assertNotIn(ANSWER, json.dumps(scene, ensure_ascii=False))

    def test_scene_details_loss(self):
        data = new_data()
        play_wrong(self.game, data, 6)
        scene = self.game.scene_details(self.game.public(data))
        self.assertEqual(scene["status"], "finished")
        self.assertEqual(scene["outcome"], "puzzle_over")
        self.assertEqual(scene["progress"], "机会用完")
        self.assertEqual(scene["attempts"], 6)
        self.assertEqual(scene["attempts_left"], 0)
        self.assertNotIn(ANSWER, json.dumps(scene, ensure_ascii=False))

    def test_scene_details_stopped_hides_answer(self):
        data = new_data()
        self.game.hint(data)
        self.game.advance(data, WRONGS[0], NoRng())
        self.game.concede(data)
        scene = self.game.scene_details(self.game.public(data))
        self.assertEqual(scene["status"], "finished")
        self.assertEqual(scene["outcome"], "stopped")
        self.assertEqual(scene["progress"], "已结束")
        self.assertEqual(scene["attempts"], 1)
        self.assertNotIn("answer", scene)
        self.assertNotIn(ANSWER, json.dumps(scene, ensure_ascii=False))

    def test_scene_details_handles_corrupt_views(self):
        for bad in ({"attempts": "x", "status": "weird"},
                    {"status": "finished", "outcome": "weird", "attempts": 99},
                    {"status": "finished", "outcome": "puzzle_win", "attempts": -5},
                    {"guesses": [{"guess": "bad"}], "attempts": 1, "status": "playing"}):
            with self.subTest(bad=bad):
                scene = self.game.scene_details(bad)
                self.assertIsNotNone(scene)
                self.assertNotIn("answer", scene)
                self.assertLessEqual(scene["attempts"], 6)

    def test_scene_details_does_not_read_answer_even_if_view_has_one(self):
        view = {"status": "playing", "answer": ANSWER, "attempts": 0, "guesses": []}
        scene = self.game.scene_details(view)
        self.assertNotIn(ANSWER, json.dumps(scene, ensure_ascii=False))


# =========================================================================== #
# Framework integration: solo and party projections
# =========================================================================== #
class FrameworkIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.game = IdiomWordleGame()
        self.registry = registry()

    def test_public_room_solo_projection(self):
        data = new_data()
        room = make_room(data)
        snapshot = public_room(room, self.registry)
        self.assertEqual(snapshot["game"], "idiom_wordle")
        self.assertEqual(snapshot["name"], "成语密语")
        self.assertEqual(snapshot["script"], "games/idiom-wordle.js")
        self.assertEqual(snapshot["phase"], "playing")
        self.assertEqual(snapshot["view"], self.game.public(data))
        self.assertEqual(snapshot["controls"]["type"], "custom")
        self.assertEqual(snapshot["outcome"], "")
        self.assertNotIn("pvp", snapshot)
        self.assertNotIn("answer", snapshot["view"])

    def test_finished_room_win_snapshot_reveals_answer(self):
        data = new_data()
        turn = play_win(self.game, data)
        room = make_room(data, outcome="puzzle_win", last_public=turn.facts)
        snapshot = finished_room(room, turn.facts, self.registry)
        self.assertEqual(snapshot["phase"], "finished")
        self.assertEqual(snapshot["outcome"], "puzzle_win")
        self.assertEqual(snapshot["view"]["answer"], ANSWER)
        self.assertEqual(snapshot["view"]["status"], "finished")
        self.assertEqual(self.game.scene_details(snapshot["view"])["progress"], "已猜中")

    def test_finished_room_stopped_snapshot_hides_answer(self):
        data = new_data()
        turn = self.game.concede(data)
        room = make_room(data, outcome="stopped", last_public=turn.facts)
        snapshot = finished_room(room, turn.facts, self.registry)
        self.assertEqual(snapshot["phase"], "finished")
        self.assertEqual(snapshot["outcome"], "stopped")
        self.assertNotIn("answer", snapshot["view"])
        self.assertNotIn(ANSWER, json.dumps(snapshot["view"], ensure_ascii=False))

    def test_core_stop_snapshot_of_unconceded_room_does_not_reveal(self):
        # The shared "收起这局" button finishes the room in the shell without
        # calling game.concede; the stored view still says playing, but the
        # top-level outcome/phase are stopped and no answer is present.
        data = new_data()
        play_wrong(self.game, data, 2)
        room = make_room(data, outcome="stopped", last_public="这局已收好。")
        snapshot = finished_room(room, "这局已收好。", self.registry)
        self.assertEqual(snapshot["phase"], "finished")
        self.assertEqual(snapshot["outcome"], "stopped")
        self.assertNotIn("answer", snapshot["view"])
        self.assertNotIn(ANSWER, json.dumps(snapshot, ensure_ascii=False))

    def test_committed_scene_solo_win_has_result_and_no_answer(self):
        data = new_data()
        turn = play_win(self.game, data)
        room = make_room(data, outcome="puzzle_win", last_public=turn.facts)
        snapshot = finished_room(room, turn.facts, self.registry)
        scene = committed_scene(snapshot, self.registry)
        self.assertEqual(scene["game"], "成语密语")
        self.assertEqual(scene["outcome"], "puzzle_win")
        self.assertEqual(scene["result"], "用户完成挑战")
        self.assertEqual(scene["progress"], "已猜中")
        self.assertNotIn(ANSWER, json.dumps(scene, ensure_ascii=False))

    def test_committed_scene_solo_stopped_has_no_answer(self):
        data = new_data()
        self.game.hint(data)
        turn = self.game.concede(data)
        room = make_room(data, outcome="stopped", last_public=turn.facts)
        snapshot = finished_room(room, turn.facts, self.registry)
        scene = committed_scene(snapshot, self.registry)
        self.assertEqual(scene["outcome"], "stopped")
        self.assertEqual(scene["result"], "这局已收起")
        self.assertNotIn(ANSWER, json.dumps(scene, ensure_ascii=False))

    def test_party_public_room_is_solo_rules_and_not_pvp(self):
        data = new_data()
        room = make_room(data, mode="party")
        snapshot = public_room(room, self.registry)
        self.assertIs(snapshot["party"], True)
        self.assertIs(snapshot["pvp"], False)
        self.assertEqual(snapshot["mode"], "party")
        self.assertEqual([seat["name"] for seat in snapshot["seats"]], ["阿青", "小满", "知秋"])
        self.assertEqual(snapshot["view"], self.game.public(data))
        self.assertNotIn("answer", snapshot["view"])
        for forbidden in ("pvp", "my_turn", "winner_seat"):
            self.assertNotIn(forbidden, snapshot["view"])

    def test_party_finished_room_reveals_answer_only_on_win_or_over(self):
        for outcome, expected_answer in (("puzzle_win", True), ("puzzle_over", True),
                                          ("stopped", False)):
            with self.subTest(outcome=outcome):
                data = new_data()
                if outcome == "puzzle_win":
                    turn = play_win(self.game, data)
                elif outcome == "puzzle_over":
                    play_wrong(self.game, data, 6)
                    turn = self.game.public(data)
                    turn = None
                else:
                    turn = self.game.concede(data)
                if outcome == "puzzle_over":
                    room = make_room(data, mode="party", outcome=outcome)
                    snapshot = finished_room(room, "六次机会用完啦。", self.registry)
                else:
                    room = make_room(data, mode="party", outcome=outcome, last_public=turn.facts)
                    snapshot = finished_room(room, turn.facts, self.registry)
                self.assertIs(snapshot["party"], True)
                self.assertIs(snapshot["pvp"], False)
                self.assertEqual(snapshot["outcome"], outcome)
                if expected_answer:
                    self.assertEqual(snapshot["view"]["answer"], ANSWER)
                else:
                    self.assertNotIn("answer", snapshot["view"])
                    self.assertNotIn(ANSWER, json.dumps(snapshot, ensure_ascii=False))

    def test_party_committed_scene_uses_team_result_and_no_answer(self):
        data = new_data()
        turn = play_win(self.game, data)
        room = make_room(data, mode="party", outcome="puzzle_win", last_public=turn.facts)
        snapshot = finished_room(room, turn.facts, self.registry)
        scene = committed_scene(snapshot, self.registry)
        self.assertIs(scene["party"], True)
        self.assertEqual(scene["result"], "好友队完成挑战")
        self.assertEqual(scene["seat_names"], ["阿青", "小满", "知秋"])
        self.assertNotIn(ANSWER, json.dumps(scene, ensure_ascii=False))

    def test_party_playing_committed_scene_has_no_answer(self):
        data = new_data()
        self.game.hint(data)
        room = make_room(data, mode="party")
        snapshot = public_room(room, self.registry)
        self.assertIs(snapshot["party"], True)
        scene = committed_scene(snapshot, self.registry)
        self.assertIs(scene["party"], True)
        self.assertEqual(scene["status"], "playing")
        self.assertNotIn("answer", json.dumps(scene, ensure_ascii=False))

    def test_committed_scene_solo_playing_has_no_answer(self):
        data = new_data()
        self.game.advance(data, WRONGS[0], NoRng())
        snapshot = public_room(make_room(data), self.registry)
        scene = committed_scene(snapshot, self.registry)
        self.assertEqual(scene["progress"], "进行中")
        self.assertNotIn(ANSWER, json.dumps(scene, ensure_ascii=False))

    def test_party_and_solo_use_same_gameplay_code_paths(self):
        data_party = new_data()
        data_solo = new_data()
        self.assertEqual(self.game.advance(data_party, WRONGS[0], NoRng()).facts,
                         self.game.advance(data_solo, WRONGS[0], NoRng()).facts)
        self.assertEqual(data_party, data_solo)
        self.assertIsNone(self.game.ai_delay(data_party))


# =========================================================================== #
# Frontend static wiring
# =========================================================================== #
class FrontendStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js_path = WEB / "games" / "idiom-wordle.js"
        cls.css_path = WEB / "games-idiom-wordle.css"
        cls.html_path = WEB / "index.html"
        cls.js = cls.js_path.read_text(encoding="utf-8")
        cls.css = cls.css_path.read_text(encoding="utf-8")
        cls.html = cls.html_path.read_text(encoding="utf-8")

    # --- files and module shape ------------------------------------------
    def test_web_assets_exist(self):
        self.assertTrue(self.js_path.is_file())
        self.assertTrue(self.css_path.is_file())
        self.assertGreater(len(self.js), 12000)
        self.assertGreater(len(self.css), 12000)

    def test_index_links_the_new_stylesheet(self):
        self.assertIn('<link rel="stylesheet" href="./assets/games-idiom-wordle.css">', self.html)

    def test_js_is_an_es_module_importing_shared_helpers(self):
        self.assertIn('import { el } from "../ui.js";', self.js)
        self.assertIn("export function render(root, room, api)", self.js)
        self.assertIn("return { update, destroy };", self.js)

    def test_js_esm_syntax_parses_when_node_is_available(self):
        node = shutil.which("node")
        if not node:
            candidates = [
                Path(r"C:\Users\19721\.dsh\dsh-runtimes\dsh-next-primary-runtime\dependencies\node\bin\node.exe"),
                Path(r"C:\Program Files\nodejs\node.exe"),
            ]
            node = next((str(path) for path in candidates if path.is_file()), None)
        if not node:
            self.skipTest("node is not available for the ESM syntax check")
        result = subprocess.run([node, "--input-type=module", "--check"], input=self.js,
                                text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    # --- class prefix consistency ----------------------------------------
    def test_every_iw_class_in_js_has_a_css_rule(self):
        js_classes = set(re.findall(r"\biw-[a-z0-9]+(?:-[a-z0-9]+)*", self.js)) - {"iw-col"}
        css_classes = set(re.findall(r"\.(iw-[a-z0-9]+(?:-[a-z0-9]+)*)", self.css))
        self.assertEqual(sorted(js_classes - css_classes), [])
        self.assertGreaterEqual(len(js_classes), 38)

    def test_every_iw_class_in_css_is_used_by_js(self):
        js_classes = set(re.findall(r"\biw-[a-z0-9]+(?:-[a-z0-9]+)*", self.js))
        css_classes = set(re.findall(r"\.(iw-[a-z0-9]+(?:-[a-z0-9]+)*)", self.css))
        self.assertEqual(sorted(css_classes - js_classes), [])

    def test_css_rules_are_scoped_to_iw_prefix(self):
        selectors = []
        for match in re.finditer(r"(?m)^[ \t]*([^{}@\n][^{}\n]*)\{", self.css):
            selector = match.group(1).strip()
            if re.match(r"^(?:from|to|\d+%)$", selector):
                continue
            selectors.append(selector)
        self.assertGreater(len(selectors), 40)
        for selector in selectors:
            for part in selector.split(","):
                part = part.strip()
                self.assertTrue(part.startswith(".iw-"), part)
        for bad in ("body {", "html {", ":root", ".primary", ".secondary",
                    ".game-view {", "#game-view"):
            self.assertNotIn(bad, self.css)
        self.assertIsNone(re.search(r"(?m)^(?:button|input|textarea|select|form|p|div|span)\s*\{", self.css))

    # --- no external resources or unsafe HTML ----------------------------
    def test_js_and_css_have_no_external_resources(self):
        for bad in ("http://", "https://", "cdn.", "@import", "url(http", "url(//", "//cdn"):
            with self.subTest(bad=bad):
                self.assertNotIn(bad, self.js)
                self.assertNotIn(bad, self.css)

    def test_css_has_no_url_or_external_fonts(self):
        self.assertNotIn("url(", self.css)
        self.assertNotIn("@font-face", self.css)

    def test_js_does_not_inject_html(self):
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write",
                    "eval(", "new Function", "setHTMLUnsafe"):
            with self.subTest(bad=bad):
                self.assertNotIn(bad, self.js)

    def test_js_does_not_use_network_apis_directly(self):
        for bad in ("fetch(", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon"):
            with self.subTest(bad=bad):
                self.assertNotIn(bad, self.js)

    def test_js_only_calls_api_move(self):
        calls = re.findall(r"\bapi\??\.[A-Za-z_]+", self.js)
        normalised = {call.replace("?.", ".") for call in calls}
        self.assertEqual(normalised, {"api.move"})
        self.assertIn("api.move(guess)", self.js)
        for bad in ("api.action", "api.request", "api.pictureLoaded", 'send("move"'):
            self.assertNotIn(bad, self.js)

    def test_js_only_builds_one_button_which_is_the_submit_control(self):
        self.assertEqual(self.js.count('el("button"'), 1)
        self.assertIn('el("button", "iw-submit", "提交")', self.js)
        self.assertEqual(self.js.count('type = "submit"'), 1)
        # No renderer-owned hint / pause / again / concede controls.
        for bad in ('"concede"', '"hint"', '"pause"', '"again"', "data-action", "again_label"):
            self.assertNotIn(bad, self.js)

    # --- real input, Enter, IME ------------------------------------------
    def test_js_uses_a_real_text_input_and_form_submit(self):
        self.assertIn('el("input", "iw-input")', self.js)
        self.assertIn('input.type = "text"', self.js)
        self.assertIn('el("form", "iw-form")', self.js)
        self.assertIn('form.addEventListener("submit"', self.js)
        self.assertIn("event.preventDefault();", self.js)
        self.assertIn("submitGuess();", self.js)

    def test_js_handles_chinese_ime_without_blocking_enter(self):
        for token in ("compositionstart", "compositionend", "event.isComposing", "composing",
                      "event.keyCode === 229", 'event.key !== "Enter"'):
            with self.subTest(token=token):
                self.assertIn(token, self.js)
        # Enter during composition is the only prevented Enter path.
        match = re.search(r'input\.addEventListener\("keydown", event => \{(.*?)\n  \}\);', self.js, re.S)
        self.assertIsNotNone(match)
        handler = match.group(1)
        self.assertIn("event.preventDefault()", handler)
        self.assertIn("event.isComposing || composing || event.keyCode === 229", handler)

    def test_js_does_not_truncate_while_composing(self):
        self.assertIn("if (composing || event.isComposing)", self.js)
        self.assertIn("if (composing || event.isComposing) {\n      paint();\n      return;\n    }", self.js)

    def test_js_limits_input_by_unicode_code_points(self):
        self.assertIn("function characters(value)", self.js)
        self.assertIn("Array.from(", self.js)
        self.assertIn("compact.slice(0, LENGTH)", self.js)
        self.assertIn("const LENGTH = 4;", self.js)
        self.assertIn("input.maxLength = 64;", self.js)
        self.assertNotIn("maxLength = 4", self.js)

    # --- board and state colours -----------------------------------------
    def test_js_builds_a_six_by_four_board(self):
        self.assertIn("const LENGTH = 4;", self.js)
        self.assertIn("const MAX_ATTEMPTS = 6;", self.js)
        self.assertIn("for (let rowIndex = 0; rowIndex < MAX_ATTEMPTS; rowIndex += 1)", self.js)
        self.assertIn("for (let colIndex = 0; colIndex < LENGTH; colIndex += 1)", self.js)
        self.assertIn('el("div", "iw-row")', self.js)
        self.assertIn('el("div", "iw-cell")', self.js)
        self.assertIn('cell.dataset.state = cellState;', self.js)
        self.assertIn("cell.textContent = char;", self.js)

    def test_js_uses_server_marks_and_labels(self):
        for state in ("exact", "present", "absent"):
            self.assertIn(f'{state}: "', self.js)
        self.assertIn("MARK_LABELS", self.js)
        self.assertIn("位置和字都正确", self.js)
        self.assertIn("字对但位置不对", self.js)
        self.assertIn("答案里没有这个字", self.js)
        self.assertIn('cellState = "typing";', self.js)

    def test_only_the_fresh_guessed_row_gets_the_flip_class(self):
        # classList.toggle(name, undefined) toggles like a one-argument call, so
        # empty rows must receive an explicit boolean or they keep flipping.
        self.assertIn('row.classList.toggle("is-new", Boolean(committed) && rowIndex === freshRow);', self.js)
        self.assertNotIn('row.classList.toggle("is-new", committed && rowIndex === freshRow);', self.js)
        self.assertIn("const fresh = freshRow;", self.js)
        self.assertIn("freshRow = -1;", self.js)

    def test_css_colours_three_states(self):
        for selector in ('.iw-cell[data-state="exact"]', '.iw-cell[data-state="present"]',
                         '.iw-cell[data-state="absent"]', '.iw-cell[data-state="typing"]'):
            with self.subTest(selector=selector):
                self.assertIn(selector, self.css)
        self.assertIn(".iw-legend-item[data-state=\"exact\"] .iw-swatch", self.css)
        self.assertIn("@keyframes iw-flip", self.css)
        self.assertIn("animation-delay: calc(var(--iw-col", self.css)

    def test_js_marks_cells_with_chinese_aria_labels(self):
        self.assertIn("第 ${rowIndex + 1} 行第 ${colIndex + 1} 格", self.js)
        self.assertIn('cell.setAttribute("aria-label"', self.js)
        self.assertIn("第 ${index + 1} 次：", self.js)
        self.assertIn('el("ol", "iw-history")', self.js)

    # --- feedback, errors, hint, terminal answer --------------------------
    def test_js_shows_progress_feedback_error_and_hint_regions(self):
        for token in ('"iw-progress"', '"iw-feedback"', '"iw-error"', '"iw-hint"',
                      '"iw-answer"', '"iw-answer-word"', '"iw-answer-note"',
                      'role", "status"', 'role", "alert"', "aria-live", "aria-atomic"):
            with self.subTest(token=token):
                self.assertIn(token, self.js)

    def test_js_error_region_is_populated_from_local_and_server_errors(self):
        self.assertIn("let localError = \"\";", self.js)
        self.assertIn("let serverError = \"\";", self.js)
        self.assertIn("const errorText = localError || serverError;", self.js)
        self.assertIn("errorBox.hidden = !errorText;", self.js)
        self.assertIn("errorBox.textContent = errorText;", self.js)
        self.assertIn("serverError = reply;", self.js)

    def test_js_hint_only_comes_from_the_public_view(self):
        self.assertIn("hint: cleanText(view.hint)", self.js)
        self.assertIn("const showHint = !state.finished && Boolean(state.hint);", self.js)
        self.assertIn("hintBox.textContent = showHint ? `提示 · ${state.hint}` : \"\";", self.js)
        self.assertNotIn("第 2 个字", self.js)
        self.assertNotIn("_hint_line", self.js)

    def test_js_answer_only_appears_after_win_or_loss(self):
        self.assertIn("const showAnswer = (state.won || state.lost) && characters(state.answer).length === LENGTH;", self.js)
        self.assertIn("answerBox.hidden = !showAnswer;", self.js)
        self.assertIn("answerWord.textContent = showAnswer ? state.answer : \"\";", self.js)
        self.assertIn("answerNote.textContent = showAnswer ? (state.won ? `第 ${attempts} 次猜中` : \"六次机会用完\") : \"\";", self.js)
        self.assertNotIn("state.stopped ? state.answer", self.js)

    def test_js_handles_paused_spectator_and_disabled_states(self):
        self.assertIn("state.spectator", self.js)
        self.assertIn("input.disabled = !interactive;", self.js)
        self.assertIn("submit.disabled = !interactive;", self.js)
        self.assertIn('input.dataset.gameDisabled = "true";', self.js)
        self.assertIn('submit.dataset.gameDisabled = "true";', self.js)
        self.assertIn("spectator: Boolean(room && room.spectator)", self.js)

    def test_js_shows_stopped_state_without_answer(self):
        self.assertIn("else if (state.stopped) progressText = \"已结束 · 这一局收起来了\";", self.js)
        self.assertIn("else if (state.lost) progressText = \"六次机会用完 · 本局结束\";", self.js)
        self.assertIn("const showAnswer = (state.won || state.lost)", self.js)

    # --- accessibility / keyboard / reduced motion ------------------------
    def test_js_provides_keyboard_and_focus_behaviour(self):
        for token in ("focusInput()", "input.focus({ preventScroll: true })",
                      'input.setAttribute("aria-invalid"', "queueMicrotask", "answerBox.hidden ? stage : answerBox"):
            with self.subTest(token=token):
                self.assertIn(token, self.js)

    def test_js_sets_enter_key_hint_and_accessible_names(self):
        for token in ('input.enterKeyHint = "done"', 'input.setAttribute("aria-label", "输入四字成语")',
                      'form.setAttribute("aria-label", "提交成语猜测")',
                      'grid.setAttribute("role", "grid")', 'grid.setAttribute("aria-rowcount", String(MAX_ATTEMPTS))',
                      'grid.setAttribute("aria-colcount", String(LENGTH))'):
            with self.subTest(token=token):
                self.assertIn(token, self.js)

    def test_css_respects_reduced_motion(self):
        self.assertIn("@media (prefers-reduced-motion: reduce)", self.css)
        self.assertIn("animation: none !important;", self.css)
        self.assertIn(".iw-row.is-new .iw-cell", self.css)

    def test_css_has_focus_visible_and_touch_styles(self):
        for token in (".iw-input:focus-visible", ".iw-submit:focus-visible", "touch-action: manipulation",
                      ".iw-input:focus"):
            with self.subTest(token=token):
                self.assertIn(token, self.css)

    # --- responsive four-viewport design ----------------------------------
    def test_css_has_container_queries_for_all_form_factors(self):
        for token in ("container-type: size", "container-name: iw-stage",
                      "@container iw-stage (min-width: 600px)",
                      "@container iw-stage (max-width: 599px) and (max-height: 520px)",
                      "@container iw-stage (min-width: 600px) and (max-height: 430px)",
                      "@container iw-stage (max-height: 190px)"):
            with self.subTest(token=token):
                self.assertIn(token, self.css)

    def test_css_tiles_scale_with_both_width_and_height(self):
        self.assertIn("--iw-cell: clamp(26px, min(16.5cqw, 7.5cqh), 56px);", self.css)
        self.assertIn("--iw-cell: clamp(14px, min(8.6cqw, 12.4cqh), 48px);", self.css)
        self.assertIn("--iw-cell: clamp(20px, min(16.4cqw, 11.8cqh), 46px);", self.css)
        self.assertIn("overflow-x: hidden;", self.css)
        self.assertIn("overflow-y: auto;", self.css)
        self.assertIn("contain: paint;", self.css)

    def test_css_hides_secondary_copy_on_short_viewports(self):
        self.assertIn(".iw-hero {\n    display: none;\n  }", self.css)
        self.assertIn(".iw-label,\n  .iw-legend,\n  .iw-help,\n  .iw-feedback {\n    display: none;\n  }", self.css)

    def test_css_layout_is_board_plus_clue_slip_on_wide_screens(self):
        self.assertIn("grid-template-columns: auto minmax(230px, 340px);", self.css)
        self.assertIn("grid-template-columns: auto minmax(210px, 310px);", self.css)
        self.assertIn(".iw-main {", self.css)
        self.assertIn(".iw-side {", self.css)

    def test_css_finished_short_view_hides_redundant_progress(self):
        self.assertIn(".iw-stage.is-finished .iw-progress", self.css)


if __name__ == "__main__":
    unittest.main()
