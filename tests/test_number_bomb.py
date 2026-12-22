"""Pure-stdlib contract tests for 数字炸弹 (``bomb_game.NumberBombGame``).

Covers metadata, the hidden bomb and RNG reproducibility, range shrinking,
strict input validation, solo AI + full game simulation, the two-seat PvP
contract, the public projection allowlist, opening/describe/hint/scene copy and
corrupt-state safety.  Frontend asset checks are static (Node only for the ESM
syntax check when available); real-browser checks live in a temporary harness
outside the repository.
"""

import asyncio
import copy
import json
import random
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astrbot_plugin_play_together.bomb_game import (  # noqa: E402
    AI_DELAY, HISTORY_LIMIT, MAX_NUMBER, MIN_NUMBER, NumberBombGame, parse_guess,
)
from astrbot_plugin_play_together.game_api import CASUAL_GAMES, Game, Turn  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
SEATS = ["阿明", "小月"]
REQUIRED_ALIASES = ("数字炸弹", "number bomb", "numberbomb", "bomb", "拆弹", "猜炸弹")
SOLO_PUBLIC_KEYS = {
    "low", "high", "range", "range_size", "guess_count", "history", "history_total",
    "last_event", "next", "status", "outcome", "finished", "rules",
}
PVP_PUBLIC_KEYS = SOLO_PUBLIC_KEYS | {"pvp", "seat_names", "sides"}
HISTORY_KEYS = {"seq", "seat", "guess", "result", "low", "high"}
SECRET_KEYS = {"bomb", "rng", "random", "random_state", "seed", "answer", "secret", "hint"}
FORBIDDEN_PVP_WORDS = ("伙伴", "你", "我", "AI")


async def forbidden_model(*args, **kwargs):
    raise AssertionError("the local bomb AI and PvP must never ask a model")


class RecordingRng:
    """Records ``randint`` calls, returns queued values and then a default."""

    def __init__(self, values=None, default=50):
        self.calls = []
        self.values = list(values or [])
        self.default = default

    def randint(self, low, high):
        self.calls.append((low, high))
        value = self.values.pop(0) if self.values else self.default
        if value == "raise":
            raise RuntimeError("rng boom")
        return value


class NumberBombBase(unittest.TestCase):
    def setUp(self):
        self.game = NumberBombGame()
        self.rng = random.Random(20261222)

    # ------------------------------------------------------------------ helpers
    def solo_data(self, bomb=50, seed=1):
        data = self.game.start({}, random.Random(seed))
        if bomb is not None:
            data["bomb"] = bomb
        return data

    def pvp_data(self, bomb=50, names=SEATS, seed=1):
        data = self.game.start({"pvp": True, "seat_names": list(names)}, random.Random(seed))
        if bomb is not None:
            data["bomb"] = bomb
        return data

    def public(self, data):
        return self.game.public(data)

    def assertPvpNeutral(self, text):
        for word in FORBIDDEN_PVP_WORDS:
            self.assertNotIn(word, text)

    def assertNoSecretKeys(self, value, path="root"):
        if isinstance(value, dict):
            for key, item in value.items():
                self.assertNotIn(key, SECRET_KEYS, f"{path}.{key}")
                self.assertNoSecretKeys(item, f"{path}.{key}")
        elif isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                self.assertNoSecretKeys(item, f"{path}[{index}]")

    def assertInvariants(self, data):
        self.assertIn(data["status"], ("playing", "user_won", "bot_won", "stopped"))
        self.assertIn(data["next"], ("human", "ai"))
        self.assertTrue(MIN_NUMBER <= data["low"] <= data["bomb"] <= data["high"] <= MAX_NUMBER)
        self.assertEqual(data["guess_count"], len(data["history"]))
        self.assertEqual(data["seq"], data["history"][-1]["seq"] if data["history"] else 0)

    def finish_solo_with_midpoints(self, data, cap=300):
        """Play a solo game where both sides use the midpoint strategy."""
        steps = 0
        while data["status"] == "playing" and steps < cap:
            steps += 1
            if data["next"] == "human":
                guess = (data["low"] + data["high"]) // 2
                self.game.advance(data, str(guess), self.rng)
            else:
                asyncio.run(self.game.ai_turn(data, self.rng, forbidden_model))
            self.assertInvariants(data)
        return steps


# ====================================================================== metadata
class MetadataTests(NumberBombBase):
    def test_class_is_game_and_basics(self):
        self.assertTrue(issubclass(NumberBombGame, Game))
        self.assertEqual(NumberBombGame.__name__, "NumberBombGame")
        game = NumberBombGame()
        self.assertEqual(game.name, "数字炸弹")
        self.assertEqual(game.short_name, "数字炸弹")
        self.assertEqual(game.icon, "炸")
        self.assertEqual(len(game.icon), 1)
        self.assertEqual(game.category, CASUAL_GAMES)
        self.assertEqual(game.web_script, "games/number-bomb.js")
        self.assertEqual(game.duration, "1–3 分钟")
        self.assertEqual(game.AI_DELAY, AI_DELAY)

    def test_required_aliases_are_present_and_unique(self):
        aliases = NumberBombGame.aliases
        self.assertEqual(len(aliases), len(set(aliases)))
        for alias in REQUIRED_ALIASES:
            self.assertIn(alias, aliases)
        self.assertTrue(all(isinstance(alias, str) and alias for alias in aliases))

    def test_description_roles_and_quick_messages(self):
        self.assertIsInstance(NumberBombGame.description, str)
        self.assertGreater(len(NumberBombGame.description), 20)
        self.assertEqual(set(NumberBombGame.player_roles), {"human", "ai"})
        messages = NumberBombGame.quick_messages
        self.assertGreaterEqual(len(messages), 3)
        for item in messages:
            self.assertIsInstance(item, tuple)
            self.assertEqual(len(item), 2)
            self.assertTrue(all(isinstance(part, str) and part.strip() for part in item))

    def test_controls_keep_shared_menu_labels(self):
        controls = self.game.controls(self.solo_data())
        self.assertEqual(controls["type"], "custom")
        self.assertEqual(controls["again_label"], "再来一局")
        self.assertEqual(controls["concede_label"], "认输")

    def test_constants_match_the_documented_board(self):
        self.assertEqual((MIN_NUMBER, MAX_NUMBER), (1, 100))
        self.assertEqual(HISTORY_LIMIT, 10)
        self.assertGreater(AI_DELAY, 0)
        self.assertEqual(NumberBombGame().AI_DELAY, AI_DELAY)


# ===================================================================== lifecycle
class LifecycleTests(NumberBombBase):
    def test_start_draws_bomb_in_range_and_resets_initial_state(self):
        bombs = set()
        for seed in range(80):
            data = self.game.start({}, random.Random(seed))
            bombs.add(data["bomb"])
            self.assertIs(type(data["bomb"]), int)
            self.assertTrue(1 <= data["bomb"] <= 100)
            self.assertEqual(data["low"], 1)
            self.assertEqual(data["high"], 100)
            self.assertEqual(data["next"], "human")
            self.assertEqual(data["status"], "playing")
            self.assertEqual(data["guess_count"], 0)
            self.assertEqual(data["history"], [])
            self.assertEqual(data["last_event"], {"seq": 0, "type": "start"})
            self.assertEqual(data["seq"], 0)
            self.assertNotIn("pvp", data)
            self.assertNotIn("seat_names", data)
            self.assertEqual(set(data), {"bomb", "low", "high", "next", "status",
                                         "guess_count", "history", "seq", "last_event"})
        self.assertGreater(len(bombs), 5)

    def test_start_uses_exactly_one_randint_call(self):
        rng = RecordingRng(default=77)
        data = self.game.start({}, rng)
        self.assertEqual(rng.calls, [(1, 100)])
        self.assertEqual(data["bomb"], 77)

    def test_start_survives_out_of_range_or_broken_rng(self):
        for value in (0, -5, 101, 150, "x", None, True, 37, "raise"):
            rng = RecordingRng(values=[value], default=50)
            data = self.game.start({}, rng)
            self.assertIs(type(data["bomb"]), int)
            self.assertTrue(1 <= data["bomb"] <= 100, value)
            self.assertTrue(self.game.opening(data).facts)

    def test_start_is_reproducible_with_the_same_seed(self):
        first = self.game.start({}, random.Random(99))
        second = self.game.start({}, random.Random(99))
        self.assertEqual(first, second)
        other = self.game.start({}, random.Random(100))
        self.assertNotEqual(first["bomb"], other["bomb"])

    def test_restart_draws_a_new_bomb_and_resets_the_round(self):
        old = self.solo_data(bomb=50)
        self.game.advance(old, "20", self.rng)
        rng = RecordingRng(default=63)
        fresh = self.game.restart({}, rng, self.game.public(old))
        self.assertEqual(rng.calls, [(1, 100)])
        self.assertEqual(fresh["bomb"], 63)
        self.assertEqual(fresh["low"], 1)
        self.assertEqual(fresh["high"], 100)
        self.assertEqual(fresh["history"], [])
        self.assertEqual(fresh["guess_count"], 0)
        self.assertEqual(fresh["next"], "human")
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(fresh["last_event"], {"seq": 0, "type": "start"})
        self.assertNotIn("pvp", fresh)

    def test_solo_start_and_restart_never_enable_pvp(self):
        fresh = self.game.start({}, random.Random(1))
        self.assertNotIn("pvp", fresh)
        self.assertNotIn("pvp", self.game.restart({}, random.Random(2), {}))
        self.assertNotIn("pvp", self.game.restart({}, random.Random(3), self.game.public(fresh)))

    def test_restart_keeps_pvp_flags_from_config_or_previous_view(self):
        data = self.pvp_data()
        rng = random.Random(5)
        by_config = self.game.restart({"pvp": True, "seat_names": SEATS}, rng, {})
        self.assertIs(by_config["pvp"], True)
        self.assertEqual(by_config["seat_names"], SEATS)
        by_previous = self.game.restart({}, rng, self.game.public(data))
        self.assertIs(by_previous["pvp"], True)
        self.assertEqual(by_previous["seat_names"], SEATS)
        partial = self.game.restart({"pvp": True}, rng, self.game.public(data))
        self.assertIs(partial["pvp"], True)
        self.assertEqual(partial["seat_names"], SEATS)
        self.assertEqual(self.game.public(partial)["seat_names"], SEATS)
        for fresh in (by_config, by_previous, partial):
            self.assertEqual(fresh["low"], 1)
            self.assertEqual(fresh["high"], 100)
            self.assertEqual(fresh["history"], [])
            self.assertEqual(fresh["status"], "playing")

    def test_restart_reads_no_private_or_forged_fields_from_previous_view(self):
        forged = self.game.public(self.pvp_data(bomb=50))
        forged.update({
            "bomb": 7, "rng": "x", "low": 40, "high": 45, "next": "ai",
            "history": [{"seq": 9, "seat": 0, "guess": 40, "result": "safe-low"}],
            "status": "user_won", "outcome": "user_won",
        })
        rng = RecordingRng(default=88)
        fresh = self.game.restart({}, rng, forged)
        self.assertEqual(fresh["bomb"], 88)
        self.assertEqual(fresh["low"], 1)
        self.assertEqual(fresh["high"], 100)
        self.assertEqual(fresh["next"], "human")
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(fresh["history"], [])
        self.assertIs(fresh["pvp"], True)
        self.assertEqual(fresh["seat_names"], SEATS)

    def test_explicit_pvp_false_in_config_wins_over_previous_view(self):
        previous = self.game.public(self.pvp_data())
        fresh = self.game.restart({"pvp": False}, random.Random(1), previous)
        self.assertNotIn("pvp", fresh)
        self.assertNotIn("seat_names", fresh)

    def test_restart_with_only_one_seat_name_falls_back_safely(self):
        fresh = self.game.restart({"pvp": True}, random.Random(4), {"pvp": True, "seat_names": ["", "小月"]})
        self.assertIs(fresh["pvp"], True)
        self.assertEqual(fresh["seat_names"], ["", "小月"])
        view = self.game.public(fresh)
        self.assertEqual(view["seat_names"], ["玩家 1", "小月"])
        self.assertIn("玩家 1", self.game.opening(fresh).facts)


# ======================================================================== parsing
class ParsingTests(NumberBombBase):
    def test_plain_digit_strings_are_accepted(self):
        for text, expected in (("1", 1), ("37", 37), ("100", 100), (" 50 ", 50),
                               ("050", 50), ("007", 7), ("\t42\n", 42)):
            self.assertEqual(parse_guess(text), expected, repr(text))

    def test_json_number_payload_and_decoded_dicts_are_accepted(self):
        self.assertEqual(parse_guess('{"number": 37}'), 37)
        self.assertEqual(parse_guess('  {"number": 100}  '), 100)
        self.assertEqual(parse_guess({"number": 1}), 1)
        self.assertEqual(parse_guess({"number": 99}), 99)

    def test_malformed_json_and_trailing_text_are_rejected(self):
        for text in ("", " ", "not-a-number", "50 60", "50,", "50abc", "abc50",
                     "第50", "[50]", "null", "true", '{"number": 50', '{"number": 50,}',
                     '{"number": 50} extra', "50\t60", "1e2", "0x10"):
            self.assertIsNone(parse_guess(text), repr(text))

    def test_float_boolean_string_and_negative_payloads_are_rejected(self):
        for text in ('{"number": 50.0}', '{"number": 50.5}', '{"number": "50"}',
                     '{"number": true}', '{"number": null}', '{"number": [50]}',
                     '{"number": {}}'):
            self.assertIsNone(parse_guess(text), text)
        # A negative JSON integer is well formed but out of range: parse_guess
        # carries it through so advance() can reject it with a range message.
        self.assertEqual(parse_guess('{"number": -1}'), -1)
        for value in (50.0, True, False, "50", None, [50], {"number": 50.0}):
            self.assertIsNone(parse_guess({"number": value}) if not isinstance(value, dict) else parse_guess(value))
        for value in (None, 50, 50.0, True, [50], ("number", 50)):
            self.assertIsNone(parse_guess(value))

    def test_unknown_extra_or_alias_fields_are_rejected(self):
        for text in ('{"guess": 50}', '{"value": 50}', '{}', '{"number": 50, "extra": 1}',
                     '{"number": 50, "guess": 50}', '{"number": 50, "value": 50}'):
            self.assertIsNone(parse_guess(text), text)
        for payload in ({"guess": 50}, {"value": 50}, {}, {"number": 50, "x": 0}):
            self.assertIsNone(parse_guess(payload), payload)

    def test_oversized_and_non_ascii_payloads_are_rejected(self):
        self.assertIsNone(parse_guess("9" * 7))
        self.assertIsNone(parse_guess("{" + '"number": ' + "9" * 300 + "}"))
        self.assertIsNone(parse_guess("9" * 500))
        self.assertIsNone(parse_guess("５０"))
        self.assertIsNone(parse_guess("五十"))
        self.assertIsNone(parse_guess("50。"))
        self.assertIsNone(parse_guess("50%"))

    def test_range_checks_happen_in_advance_not_in_parse(self):
        self.assertEqual(parse_guess("0"), 0)
        self.assertEqual(parse_guess("101"), 101)
        self.assertEqual(parse_guess("-5"), None)

    def test_advance_accepts_plain_json_and_dict_payloads_identically(self):
        results = []
        for payload in ("50", '{"number": 50}', {"number": 50}):
            data = self.solo_data(bomb=70)
            turn = self.game.advance(data, payload, self.rng)
            self.assertFalse(turn.finished)
            results.append((copy.deepcopy(data), turn.facts))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[1], results[2])
        self.assertEqual(results[0][0]["low"], 51)
        self.assertEqual(results[0][0]["history"][0]["guess"], 50)

    def test_invalid_payloads_never_mutate_state_or_consume_rng(self):
        data = self.solo_data(bomb=50)
        rng = RecordingRng(default=50)
        for text in ("", "   ", "abc", "50.0", "1e2", "-5", "[50]", "null", "true",
                     '{"number": 50.0}', '{"number": "50"}', '{"number": true}',
                     '{"guess": 50}', '{"value": 50}', '{"number": 50, "x": 1}', "{}",
                     '{"number": 50', "9" * 7, "第50", "５０", "50 60"):
            before = copy.deepcopy(data)
            turn = self.game.advance(data, text, rng)
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.generated)
            self.assertFalse(turn.finished)
            self.assertEqual(turn.outcome, "")
            self.assertEqual(data, before, repr(text))
            self.assertEqual(rng.calls, [], repr(text))

    def test_out_of_range_guesses_are_rejected_without_mutation(self):
        data = self.solo_data(bomb=50)
        rng = RecordingRng(default=50)
        for guess in ("0", "101", "150", "999", "100000", '{"number": -1}'):
            before = copy.deepcopy(data)
            turn = self.game.advance(data, guess, rng)
            self.assertFalse(turn.finished, guess)
            self.assertEqual(data, before, guess)
            self.assertEqual(rng.calls, [], guess)
            self.assertIn("没有生效", turn.facts)
            self.assertIn("1～100", turn.facts)
        # The two edges of the range are legal and do change state.
        for guess in ("1", "100"):
            probe = self.solo_data(bomb=50)
            reply = self.game.advance(probe, guess, rng)
            self.assertFalse(reply.finished)
            self.assertEqual(probe["guess_count"], 1)

    def test_shrunk_range_rejects_old_and_outside_numbers(self):
        data = self.solo_data(bomb=50)
        self.game.advance(data, "30", self.rng)  # safe-low -> [31, 100], AI turn
        data["next"] = "human"  # inspect the range gate directly
        before = copy.deepcopy(data)
        for guess in ("1", "15", "30", "101", "1000"):
            turn = self.game.advance(data, guess, self.rng)
            self.assertFalse(turn.finished)
            self.assertEqual(data, before, guess)
            self.assertIn("31～100", turn.facts)
        turn = self.game.advance(data, "31", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["low"], 32)

    def test_json_and_dict_payloads_with_aliases_both_rejected(self):
        for payload in ('{"guess": 50}', '{"value": 50}', {"guess": 50}, {"value": 50}):
            data = self.solo_data(bomb=70)
            before = copy.deepcopy(data)
            self.game.advance(data, payload, self.rng)
            self.assertEqual(data, before, payload)

    def test_unicode_digits_and_whitespace_inside_are_rejected(self):
        data = self.solo_data(bomb=50)
        before = copy.deepcopy(data)
        for text in ("５０", "50\u00a060", "5 0", "50\n60", "５", "٥٠"):
            self.game.advance(data, text, self.rng)
            self.assertEqual(data, before, repr(text))


# ========================================================================== range
class RangeTests(NumberBombBase):
    def test_guess_below_bomb_raises_low(self):
        data = self.solo_data(bomb=50)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, "30", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["low"], 31)
        self.assertEqual(data["high"], 100)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["guess_count"], 1)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["last_event"], {"seq": 1, "type": "safe", "seat": 0, "guess": 30,
                                              "result": "safe-low", "low": 31, "high": 100})
        self.assertEqual(data["history"], [{"seq": 1, "seat": 0, "guess": 30,
                                             "result": "safe-low", "low": 31, "high": 100}])
        self.assertIn("猜低了", turn.facts)
        self.assertIn("31～100", turn.facts)
        self.assertIn("轮到伙伴", turn.facts)
        self.assertEqual(before["low"], 1)

    def test_guess_above_bomb_lowers_high(self):
        data = self.solo_data(bomb=50)
        turn = self.game.advance(data, "70", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["low"], 1)
        self.assertEqual(data["high"], 69)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["last_event"]["result"], "safe-high")
        self.assertEqual(data["history"][-1]["result"], "safe-high")
        self.assertIn("猜高了", turn.facts)
        self.assertIn("1～69", turn.facts)

    def test_guessing_the_low_edge_shrinks_the_range(self):
        data = self.solo_data(bomb=50)
        turn = self.game.advance(data, "1", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual((data["low"], data["high"]), (2, 100))
        self.assertEqual(data["history"][-1]["result"], "safe-low")
        self.assertNotIn("1", [data["history"][-1]["guess"]])
        self.assertTrue(turn.generated)

    def test_guessing_the_high_edge_shrinks_the_range(self):
        data = self.solo_data(bomb=50)
        turn = self.game.advance(data, "100", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual((data["low"], data["high"]), (1, 99))
        self.assertEqual(data["history"][-1]["result"], "safe-high")

    def test_mid_guess_narrows_to_the_correct_half(self):
        data = self.pvp_data(bomb=37)
        self.game.advance(data, "50", self.rng)
        self.assertEqual((data["low"], data["high"]), (1, 49))
        self.assertEqual(data["next"], "ai")
        self.game.advance(data, "25", self.rng)
        self.assertEqual((data["low"], data["high"]), (26, 49))
        self.assertEqual(data["next"], "human")
        self.game.advance(data, "36", self.rng)
        self.assertEqual((data["low"], data["high"]), (37, 49))
        self.game.advance(data, "38", self.rng)
        self.assertEqual((data["low"], data["high"]), (37, 37))
        self.assertEqual(data["next"], "human")

    def test_range_collapses_to_one_number_and_forces_the_guess(self):
        data = self.pvp_data(bomb=37)
        self.game.advance(data, "38", self.rng)   # seat 0: high -> 37 -> [1, 37]
        turn = self.game.advance(data, "36", self.rng)   # seat 1: low -> 37 -> [37, 37]
        self.assertEqual((data["low"], data["high"]), (37, 37))
        self.assertEqual(data["next"], "human")
        self.assertIn("只剩 37 这一个数字", turn.facts)
        self.assertIn("只能猜它并出局", turn.facts)
        turn = self.game.advance(data, "37", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(data["status"], "bot_won")

    def test_forced_last_number_loses_for_the_side_to_move(self):
        # PvP: seat 0 (human side) is forced to guess the only remaining number.
        first = self.pvp_data(bomb=1)
        self.game.advance(first, "2", self.rng)   # [1, 1], seat 1 to move
        self.assertEqual((first["low"], first["high"], first["next"]), (1, 1, "ai"))
        turn = self.game.advance(first, "1", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(first["status"], "user_won")

        # PvP: seat 1 hits the last number.
        second = self.pvp_data(bomb=100)
        self.game.advance(second, "99", self.rng)  # [100, 100], seat 1 to move
        self.assertEqual((second["low"], second["high"], second["next"]), (100, 100, "ai"))
        turn = self.game.advance(second, "100", self.rng)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(second["history"][-1]["seat"], 1)

        # PvP: seat 0 guesses a miss that hands seat 1 the single remaining bomb.
        third = self.pvp_data(bomb=50)
        self.game.advance(third, "51", self.rng)   # [1, 50]? no: guess>bomb -> [1, 50]
        self.assertEqual((third["low"], third["high"]), (1, 50))
        self.game.advance(third, "49", self.rng)   # seat 1 -> [50, 50], seat 0 to move
        self.assertEqual((third["low"], third["high"], third["next"]), (50, 50, "human"))
        self.assertIn("只能猜它并出局", self.game.hint(third).facts)
        turn = self.game.advance(third, "50", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")

    def test_solo_last_number_is_forced_for_the_ai(self):
        data = self.solo_data(bomb=50)
        data["low"], data["high"] = 49, 50
        self.game.advance(data, "49", self.rng)   # -> [50, 50], AI to move
        self.assertEqual((data["low"], data["high"], data["next"]), (50, 50, "ai"))
        self.assertGreater(self.game.ai_delay(data), 0)
        turn = asyncio.run(self.game.ai_turn(data, self.rng, forbidden_model))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("伙伴猜了 50", turn.facts)
        self.assertIn("你赢了", turn.facts)

    def test_solo_last_number_is_forced_for_the_user(self):
        data = self.solo_data(bomb=50)
        data["low"], data["high"], data["next"] = 50, 50, "human"
        turn = self.game.advance(data, "50", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["next"], "ai")

    def test_bomb_on_both_boundaries_is_handled(self):
        low = self.solo_data(bomb=1)
        turn = self.game.advance(low, "1", self.rng)
        self.assertEqual((turn.outcome, low["status"], low["next"]), ("bot_won", "bot_won", "ai"))
        self.assertEqual(low["history"][-1]["result"], "bomb")
        high = self.solo_data(bomb=100)
        turn = self.game.advance(high, "100", self.rng)
        self.assertEqual((turn.outcome, high["status"]), ("bot_won", "bot_won"))
        self.assertEqual(high["history"][-1]["result"], "bomb")
        self.assertEqual(high["guess_count"], 1)

    def test_public_history_keeps_the_latest_ten_entries(self):
        data = self.pvp_data(bomb=100)
        for guess in range(1, 12):
            turn = self.game.advance(data, str(guess), self.rng)
            self.assertFalse(turn.finished, guess)
        self.assertEqual(data["guess_count"], 11)
        self.assertEqual(len(data["history"]), 11)
        view = self.game.public(data)
        self.assertEqual(view["history_total"], 11)
        self.assertEqual(len(view["history"]), HISTORY_LIMIT)
        self.assertEqual([item["guess"] for item in view["history"]], list(range(2, 12)))
        self.assertEqual([item["seq"] for item in view["history"]], list(range(2, 12)))
        self.assertEqual((view["low"], view["high"], view["range_size"]), (12, 100, 89))
        self.assertEqual(view["history"][0]["result"], "safe-low")
        self.assertEqual(view["history"][0]["low"], 3)

    def test_guess_count_and_seq_march_forward(self):
        data = self.pvp_data(bomb=80)
        for index, guess in enumerate((40, 60, 70, 75), start=1):
            turn = self.game.advance(data, str(guess), self.rng)
            self.assertFalse(turn.finished)
            self.assertEqual(data["guess_count"], index)
            self.assertEqual(data["seq"], index)
            self.assertEqual(data["history"][-1]["seq"], index)
            self.assertEqual(data["history"][-1]["seat"], (index - 1) % 2)
            self.assertEqual(data["next"], "ai" if index % 2 == 1 else "human")

    def test_range_never_becomes_empty_in_random_pvp_games(self):
        for seed in range(25):
            rng = random.Random(seed)
            data = self.pvp_data(bomb=rng.randint(1, 100))
            guard = 0
            while data["status"] == "playing" and guard < 150:
                guard += 1
                low, high = data["low"], data["high"]
                self.assertLessEqual(low, high)
                self.assertTrue(low <= data["bomb"] <= high)
                guess = rng.randint(low, high)
                self.game.advance(data, json.dumps({"number": guess}), rng)
                if data["status"] == "playing":
                    self.assertTrue(data["low"] <= data["bomb"] <= data["high"])
                    self.assertTrue(1 <= data["low"] <= data["high"] <= 100)
            self.assertNotEqual(data["status"], "playing", f"seed {seed} did not finish")
            self.assertLessEqual(guard, 101)


# ====================================================================== solo flow
class SoloFlowTests(NumberBombBase):
    def test_user_hits_bomb_and_loses(self):
        data = self.solo_data(bomb=42)
        turn = self.game.advance(data, "42", self.rng)
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["guess_count"], 1)
        self.assertEqual(data["history"][-1]["result"], "bomb")
        self.assertEqual(data["history"][-1]["seat"], 0)
        self.assertIn("你猜了 42", turn.facts)
        self.assertIn("正中炸弹", turn.facts)
        self.assertIn("伙伴拿下", turn.facts)
        view = self.game.public(data)
        self.assertEqual((view["status"], view["outcome"], view["finished"]), ("bot_won", "bot_won", True))
        self.assertEqual(view["last_event"]["type"], "bomb")
        self.assertEqual(view["last_event"]["result"], "bomb")

    def test_ai_hits_bomb_and_user_wins(self):
        data = self.solo_data(bomb=10)
        data["low"], data["high"], data["next"] = 10, 10, "ai"
        turn = asyncio.run(self.game.ai_turn(data, self.rng, forbidden_model))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["history"][-1]["guess"], 10)
        self.assertEqual(data["history"][-1]["seat"], 1)
        self.assertEqual(data["history"][-1]["result"], "bomb")
        self.assertIn("伙伴猜了 10", turn.facts)
        self.assertIn("你赢了", turn.facts)
        self.assertEqual(self.game.public(data)["outcome"], "user_won")

    def test_human_guess_while_ai_is_to_move_is_ignored(self):
        data = self.solo_data(bomb=70)
        self.game.advance(data, "50", self.rng)
        self.assertEqual(data["next"], "ai")
        before = copy.deepcopy(data)
        rng = RecordingRng(default=70)
        for text in ("75", "60", "70", "abc", "999"):
            turn = self.game.advance(data, text, rng)
            self.assertFalse(turn.finished)
            self.assertEqual(data, before, text)
            self.assertEqual(rng.calls, [])
            self.assertIn("等伙伴猜完", turn.facts)

    def test_ai_turn_during_the_user_turn_is_ignored(self):
        data = self.solo_data(bomb=50)
        before = copy.deepcopy(data)
        rng = RecordingRng(default=50)
        turn = asyncio.run(self.game.ai_turn(data, rng, forbidden_model))
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(data, before)
        self.assertEqual(rng.calls, [])
        self.assertIn("轮到你", turn.facts)
        self.assertIsNone(self.game.ai_delay(data))

    def test_ai_delay_matrix(self):
        data = self.solo_data(bomb=50)
        self.assertIsNone(self.game.ai_delay(data))
        data["next"] = "ai"
        self.assertEqual(self.game.ai_delay(data), AI_DELAY)
        self.assertGreater(self.game.ai_delay(data), 0)
        data["status"] = "user_won"
        self.assertIsNone(self.game.ai_delay(data))
        stopped = self.solo_data(bomb=50)
        self.game.concede(stopped)
        self.assertIsNone(self.game.ai_delay(stopped))
        broken = self.solo_data(bomb=50)
        broken["bomb"] = "x"
        self.assertIsNone(self.game.ai_delay(broken))

    def test_ai_uses_midpoint_with_rng_for_even_windows(self):
        low = self.solo_data(bomb=10)
        low["low"], low["high"], low["next"] = 1, 10, "ai"
        rng = RecordingRng(values=[0])
        turn = asyncio.run(self.game.ai_turn(low, rng, forbidden_model))
        self.assertEqual(rng.calls, [(0, 1)])
        self.assertFalse(turn.finished)
        self.assertEqual(low["history"][-1]["guess"], 5)
        self.assertEqual((low["low"], low["high"], low["next"]), (6, 10, "human"))
        self.assertIn("伙伴猜了 5", turn.facts)
        self.assertIn("猜低了", turn.facts)

        high = self.solo_data(bomb=10)
        high["low"], high["high"], high["next"] = 1, 10, "ai"
        rng = RecordingRng(values=[1])
        asyncio.run(self.game.ai_turn(high, rng, forbidden_model))
        self.assertEqual(rng.calls, [(0, 1)])
        self.assertEqual(high["history"][-1]["guess"], 6)
        self.assertEqual((high["low"], high["high"], high["next"]), (7, 10, "human"))

        other = self.solo_data(bomb=10)
        other["low"], other["high"], other["next"] = 1, 10, "ai"
        fallback = RecordingRng(values=["bad"])
        asyncio.run(self.game.ai_turn(other, fallback, forbidden_model))
        self.assertEqual(other["history"][-1]["guess"], 5)

    def test_ai_uses_unique_midpoint_without_rng_for_odd_windows(self):
        data = self.solo_data(bomb=9)
        data["low"], data["high"], data["next"] = 1, 9, "ai"
        rng = RecordingRng(values=["raise"])
        turn = asyncio.run(self.game.ai_turn(data, rng, forbidden_model))
        self.assertEqual(rng.calls, [])
        self.assertFalse(turn.finished)
        self.assertEqual(data["history"][-1]["guess"], 5)
        self.assertEqual((data["low"], data["high"], data["next"]), (6, 9, "human"))

    def test_ai_never_asks_the_model_and_ignores_speak(self):
        data = self.solo_data(bomb=40)
        data["next"] = "ai"
        asyncio.run(self.game.ai_turn(data, self.rng, forbidden_model))
        self.assertEqual(data["guess_count"], 1)
        self.assertTrue(data["history"][-1]["guess"] in (50,) or 1 <= data["history"][-1]["guess"] <= 100)

    def test_ai_guess_is_always_inside_the_current_range(self):
        for seed in range(30):
            rng = random.Random(seed)
            data = self.game.start({}, rng)
            guard = 0
            while data["status"] == "playing" and guard < 150:
                guard += 1
                if data["next"] == "human":
                    low, high = data["low"], data["high"]
                    self.game.advance(data, str((low + high) // 2), rng)
                else:
                    low, high = data["low"], data["high"]
                    asyncio.run(self.game.ai_turn(data, rng, forbidden_model))
                    guess = data["history"][-1]["guess"]
                    self.assertTrue(low <= guess <= high, (seed, low, guess, high))
                    self.assertEqual(data["history"][-1]["seat"], 1)
            self.assertNotEqual(data["status"], "playing")
            self.assertLessEqual(guard, 101)

    def test_full_solo_games_terminate_with_both_outcomes(self):
        outcomes = {"user_won": 0, "bot_won": 0}
        for seed in range(40):
            rng = random.Random(seed)
            data = self.game.start({}, rng)
            steps = self.finish_solo_with_midpoints(data)
            self.assertLessEqual(steps, 101)
            self.assertIn(data["status"], outcomes)
            outcomes[data["status"]] += 1
            self.assertEqual(data["history"][-1]["result"], "bomb")
            self.assertEqual(data["history"][-1]["seat"],
                             0 if data["status"] == "bot_won" else 1)
            self.assertEqual(data["next"], "ai" if data["status"] == "bot_won" else "human")
            view = self.game.public(data)
            self.assertTrue(view["finished"])
            self.assertEqual(view["outcome"], data["status"])
            self.assertNotIn("pvp", view)
        self.assertGreater(outcomes["user_won"], 0)
        self.assertGreater(outcomes["bot_won"], 0)

    def test_solo_outcome_mapping_is_stable(self):
        # The guesser always loses; solo user loss = bot_won, AI loss = user_won.
        table = [(0, "bot_won"), (1, "user_won")]
        for seat, expected in table:
            data = self.solo_data(bomb=50)
            data["next"] = "human" if seat == 0 else "ai"
            if seat == 1:
                data["low"], data["high"] = 50, 50
            before_seat = seat
            if seat == 0:
                turn = self.game.advance(data, "50", self.rng)
            else:
                turn = asyncio.run(self.game.ai_turn(data, self.rng, forbidden_model))
            self.assertEqual(turn.outcome, expected)
            self.assertEqual(data["status"], expected)
            self.assertEqual(data["history"][-1]["seat"], before_seat)
            self.assertEqual(data["next"], "ai" if expected == "bot_won" else "human")

    def test_ai_rng_use_is_reproducible_for_the_same_seed(self):
        def script(seed):
            rng = random.Random(seed)
            data = self.game.start({}, rng)
            history = []
            guard = 0
            while data["status"] == "playing" and guard < 150:
                guard += 1
                if data["next"] == "human":
                    self.game.advance(data, str((data["low"] + data["high"]) // 2), rng)
                else:
                    asyncio.run(self.game.ai_turn(data, rng, forbidden_model))
            return data["bomb"], data["history"], data["status"]
        self.assertEqual(script(17), script(17))
        self.assertNotEqual(script(17)[1], script(18)[1])

    def test_different_rng_streams_change_even_window_ai_choices(self):
        def ai_guess(value):
            data = self.solo_data(bomb=10)
            data["low"], data["high"], data["next"] = 1, 10, "ai"
            asyncio.run(self.game.ai_turn(data, RecordingRng(values=[value]), forbidden_model))
            return data["history"][-1]["guess"]
        self.assertEqual(ai_guess(0), 5)
        self.assertEqual(ai_guess(1), 6)
        self.assertEqual(ai_guess(2), 5)
        self.assertEqual(ai_guess(3), 6)

    def test_finished_solo_game_rejects_everything(self):
        data = self.solo_data(bomb=50)
        self.game.advance(data, "50", self.rng)
        before = copy.deepcopy(data)
        rng = RecordingRng(default=50)
        for text in ("50", "25", "abc", "999"):
            turn = self.game.advance(data, text, rng)
            self.assertFalse(turn.finished)
            self.assertEqual(data, before, text)
        turn = asyncio.run(self.game.ai_turn(data, rng, forbidden_model))
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        hint = self.game.hint(data)
        self.assertIsInstance(hint, Turn)
        self.assertFalse(hint.finished)
        self.assertEqual(data, before)
        late = self.game.concede(data)
        self.assertTrue(late.finished)
        self.assertEqual(late.outcome, "bot_won")
        self.assertEqual(data, before)
        self.assertEqual(rng.calls, [])
        self.assertEqual(self.game.ai_delay(data), None)

    def test_stopped_solo_game_is_frozen(self):
        data = self.solo_data(bomb=50)
        self.game.advance(data, "20", self.rng)   # next is ai
        data["next"] = "human"
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["last_event"], {"seq": 2, "type": "stopped"})
        self.assertEqual(data["guess_count"], 1)
        self.assertEqual(data["low"], 21)
        view = self.game.public(data)
        self.assertEqual((view["status"], view["outcome"], view["finished"]), ("stopped", "stopped", True))
        before = copy.deepcopy(data)
        self.assertFalse(self.game.advance(data, "50", self.rng).finished)
        self.assertEqual(asyncio.run(self.game.ai_turn(data, self.rng, forbidden_model)).finished, False)
        self.assertFalse(self.game.hint(data).finished)
        late = self.game.concede(data)
        self.assertEqual((late.outcome, late.finished), ("stopped", True))
        self.assertEqual(data, before)
        self.assertIsNone(self.game.ai_delay(data))

    def test_solo_concede_can_happen_before_any_guess(self):
        data = self.solo_data(bomb=50)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["guess_count"], 0)
        self.assertEqual(data["next"], "human")
        self.assertIn("收在这里", turn.facts)

    def test_valid_move_turn_metadata(self):
        data = self.solo_data(bomb=50)
        miss = self.game.advance(data, "20", self.rng)
        self.assertIsInstance(miss, Turn)
        self.assertTrue(miss.generated)
        self.assertFalse(miss.finished)
        self.assertEqual(miss.outcome, "")
        self.assertTrue(miss.feeling)
        self.assertTrue(miss.facts)
        hit = self.solo_data(bomb=50)
        won = self.game.advance(hit, "50", self.rng)
        self.assertTrue(won.finished)
        self.assertEqual(won.outcome, "bot_won")
        self.assertTrue(won.generated)

    def test_solo_public_after_ai_miss_reports_your_turn(self):
        data = self.solo_data(bomb=39)
        data["low"], data["high"] = 30, 39
        data["next"] = "ai"
        asyncio.run(self.game.ai_turn(data, RecordingRng(values=[1]), forbidden_model))
        view = self.game.public(data)
        self.assertEqual(view["next"], "human")
        self.assertFalse(view["finished"])
        self.assertEqual(view["history"][-1]["seat"], 1)
        self.assertEqual(view["history"][-1]["result"], "safe-low")
        self.assertEqual((view["low"], view["high"]), (36, 39))
        self.assertEqual(view["history"][-1]["guess"], 35)
        self.assertEqual(view["guess_count"], 1)
        self.assertEqual(view["last_event"]["seat"], 1)


# ====================================================================== pvp flow
class PvpFlowTests(NumberBombBase):
    def test_pvp_start_and_public_flags(self):
        data = self.pvp_data()
        self.assertIs(data["pvp"], True)
        self.assertEqual(data["seat_names"], SEATS)
        self.assertEqual(data["next"], "human")
        view = self.game.public(data)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], SEATS)
        self.assertEqual(view["sides"], ["先手", "后手"])
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["outcome"], "")
        self.assertFalse(view["finished"])
        self.assertEqual(view["range"], [1, 100])
        self.assertEqual(set(view), PVP_PUBLIC_KEYS)
        self.assertNoSecretKeys(view)
        # Public rules stay neutral in PvP.
        self.assertPvpNeutral(view["rules"])
        self.assertIn(SEATS[0], view["rules"])
        self.assertIn(SEATS[1], view["rules"])

    def test_pvp_seat0_then_seat1_guess_alternately(self):
        data = self.pvp_data(bomb=80)
        first = self.game.advance(data, "50", self.rng)
        self.assertFalse(first.finished)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["history"][-1]["seat"], 0)
        self.assertEqual(data["history"][-1]["result"], "safe-low")
        self.assertEqual(data["last_event"]["seat"], 0)
        self.assertIn(SEATS[0], first.facts)
        self.assertIn("轮到 小月", first.facts)
        self.assertPvpNeutral(first.facts)

        second = self.game.advance(data, "75", self.rng)
        self.assertFalse(second.finished)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["history"][-1]["seat"], 1)
        self.assertEqual(data["history"][-1]["result"], "safe-low")
        self.assertEqual(data["last_event"]["seat"], 1)
        self.assertIn(SEATS[1], second.facts)
        self.assertIn("轮到 阿明", second.facts)
        self.assertPvpNeutral(second.facts)
        self.assertEqual((data["low"], data["high"]), (76, 100))
        self.assertIs(data["pvp"], True)
        self.assertEqual(data["seat_names"], SEATS)

    def test_pvp_advance_acts_for_whichever_side_next_names(self):
        # The room shell enforces the seat; the rules always trust data["next"].
        data = self.pvp_data(bomb=50)
        data["next"] = "ai"
        self.game.advance(data, "30", self.rng)
        self.assertEqual(data["history"][-1]["seat"], 1)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["low"], 31)

    def test_pvp_seat0_can_win_when_seat1_hits_the_bomb(self):
        data = self.pvp_data(bomb=30)
        self.game.advance(data, "50", self.rng)   # seat 0 miss -> [1, 49], seat 1 to move
        self.assertEqual(data["next"], "ai")
        turn = self.game.advance(data, "30", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["history"][-1]["seat"], 1)
        self.assertEqual(data["history"][-1]["result"], "bomb")
        self.assertIn(SEATS[1], turn.facts)
        self.assertIn("正中炸弹", turn.facts)
        self.assertIn("由 阿明 拿下", turn.facts)
        self.assertPvpNeutral(turn.facts)

    def test_pvp_seat1_can_win_when_seat0_hits_the_bomb(self):
        data = self.pvp_data(bomb=30)
        turn = self.game.advance(data, "30", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["history"][-1]["seat"], 0)
        self.assertIn(SEATS[0], turn.facts)
        self.assertIn("由 小月 拿下", turn.facts)
        self.assertPvpNeutral(turn.facts)
        view = self.game.public(data)
        self.assertEqual((view["status"], view["outcome"], view["finished"]), ("bot_won", "bot_won", True))

    def test_pvp_finished_game_rejects_further_guesses_without_mutation(self):
        data = self.pvp_data(bomb=30)
        self.game.advance(data, "30", self.rng)
        before = copy.deepcopy(data)
        rng = RecordingRng(default=30)
        for text in ("30", "20", "50", "abc", "", "999"):
            turn = self.game.advance(data, text, rng)
            self.assertIsInstance(turn, Turn)
            self.assertFalse(turn.finished)
            self.assertEqual(data, before, text)
            self.assertEqual(rng.calls, [])
        self.assertIsNone(self.game.ai_delay(data))

    def test_pvp_concede_by_seat0_forfeits_to_seat1(self):
        data = self.pvp_data(bomb=50)
        self.assertEqual(data["next"], "human")
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["guess_count"], 0)
        self.assertEqual(data["last_event"], {"seq": 1, "type": "concede", "seat": 0,
                                              "winner": 1, "outcome": "bot_won"})
        self.assertIn(SEATS[0], turn.facts)
        self.assertIn(SEATS[1], turn.facts)
        self.assertIn("认输了", turn.facts)
        self.assertIn("还没开始猜", turn.facts)
        self.assertPvpNeutral(turn.facts)
        view = self.game.public(data)
        self.assertEqual((view["status"], view["outcome"], view["finished"]), ("bot_won", "bot_won", True))
        self.assertEqual(view["last_event"]["type"], "concede")
        self.assertEqual(view["last_event"]["seat"], 0)

    def test_pvp_concede_by_seat1_forfeits_to_seat0(self):
        data = self.pvp_data(bomb=50)
        self.game.advance(data, "20", self.rng)
        self.assertEqual(data["next"], "ai")
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["guess_count"], 1)
        self.assertEqual(data["last_event"]["seat"], 1)
        self.assertEqual(data["last_event"]["winner"], 0)
        self.assertIn(SEATS[1], turn.facts)
        self.assertIn("由阿明拿下", turn.facts)
        self.assertIn("已经猜了 1 次", turn.facts)
        self.assertPvpNeutral(turn.facts)
        self.assertEqual(self.game.public(data)["outcome"], "user_won")

    def test_pvp_concede_after_a_win_never_overwrites_it(self):
        for outcome, setup in (("user_won", "seat1"), ("bot_won", "seat0")):
            data = self.pvp_data(bomb=30)
            if setup == "seat1":
                self.game.advance(data, "50", self.rng)
                self.game.advance(data, "30", self.rng)
            else:
                self.game.advance(data, "30", self.rng)
            self.assertEqual(data["status"], outcome)
            before = copy.deepcopy(data)
            late = self.game.concede(data)
            self.assertTrue(late.finished)
            self.assertEqual(late.outcome, outcome)
            self.assertEqual(data, before, outcome)

    def test_pvp_concede_preserves_range_history_and_counts(self):
        data = self.pvp_data(bomb=70)
        self.game.advance(data, "40", self.rng)
        self.game.advance(data, "60", self.rng)
        before_history = copy.deepcopy(data["history"])
        self.game.concede(data)
        self.assertEqual(data["history"], before_history)
        self.assertEqual(data["guess_count"], 2)
        self.assertEqual((data["low"], data["high"]), (61, 100))
        self.assertEqual(data["seq"], 3)

    def test_pvp_ai_delay_is_always_none(self):
        data = self.pvp_data(bomb=50)
        self.assertIsNone(self.game.ai_delay(data))
        data["next"] = "ai"
        self.assertIsNone(self.game.ai_delay(data))
        self.game.concede(data)
        self.assertIsNone(self.game.ai_delay(data))
        finished = self.pvp_data(bomb=10)
        finished["next"] = "ai"
        self.game.advance(finished, "10", self.rng)
        self.assertEqual(finished["status"], "user_won")
        self.assertIsNone(self.game.ai_delay(finished))

    def test_pvp_ai_turn_is_a_harmless_noop(self):
        for next_turn in ("human", "ai"):
            data = self.pvp_data(bomb=50)
            data["next"] = next_turn
            before = copy.deepcopy(data)
            rng = RecordingRng(default=50)
            turn = asyncio.run(self.game.ai_turn(data, rng, forbidden_model))
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.generated)
            self.assertFalse(turn.finished)
            self.assertEqual(data, before, next_turn)
            self.assertEqual(rng.calls, [], next_turn)
            self.assertPvpNeutral(turn.facts)

    def test_pvp_ai_turn_after_finish_is_still_harmless(self):
        data = self.pvp_data(bomb=30)
        self.game.advance(data, "30", self.rng)
        before = copy.deepcopy(data)
        turn = asyncio.run(self.game.ai_turn(data, RecordingRng(default=30), forbidden_model))
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)

    def test_pvp_opening_is_neutral_and_names_both_seats(self):
        data = self.pvp_data()
        turn = self.game.opening(data)
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        for name in SEATS:
            self.assertIn(name, turn.facts)
        self.assertIn("先手", turn.facts)
        self.assertIn("后手", turn.facts)
        self.assertIn("1～100", turn.facts)
        self.assertIn("猜中炸弹", turn.facts)
        self.assertIn("只剩一个数字", turn.facts)
        self.assertPvpNeutral(turn.facts)

    def test_pvp_opening_after_range_shrank_still_uses_current_range(self):
        data = self.pvp_data(bomb=70)
        self.game.advance(data, "40", self.rng)
        facts = self.game.opening(data).facts
        self.assertIn("41～100", facts)
        self.assertNotIn("当前安全区是 1～100", facts)

    def test_pvp_instructions_are_complete_and_neutral(self):
        data = self.pvp_data()
        rules = self.game.instructions(data)
        self.assertIsInstance(rules, str)
        for name in SEATS:
            self.assertIn(name, rules)
        for keyword in ('"human"', '"ai"', "user_won", "bot_won", "stopped",
                        "safe-high", "safe-low", "low==high", "number", "提示", "认输",
                        "bomb", "history"):
            self.assertIn(keyword, rules)
        self.assertIn("席 0", rules)
        self.assertIn("席 1", rules)
        self.assertPvpNeutral(rules)

    def test_solo_opening_and_instructions_keep_partner_wording(self):
        data = self.solo_data()
        opening = self.game.opening(data)
        self.assertIn("你", opening.facts)
        self.assertIn("我", opening.facts)
        self.assertIn("1～100", opening.facts)
        self.assertNotIn("双人", opening.facts)
        rules = self.game.instructions(data)
        self.assertIn("伙伴", rules)
        self.assertIn("用户", rules)
        self.assertIn("1～100", rules)
        self.assertIn("单人", rules)

    def test_pvp_hint_is_midpoint_advice_for_both_sides_without_mutation(self):
        data = self.pvp_data(bomb=73)
        for label, prepare in (("seat0", lambda: None), ("seat1", lambda: self.game.advance(data, "40", self.rng))):
            prepare()
            before = copy.deepcopy(data)
            turn = self.game.hint(data)
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.generated)
            self.assertFalse(turn.finished)
            self.assertEqual(data, before, label)
            self.assertIn("提示", turn.facts)
            self.assertIn(f"{data['low']}～{data['high']}", turn.facts)
            middle = (data["low"] + data["high"]) // 2
            self.assertIn(str(middle), turn.facts)
            self.assertNotIn(str(73), turn.facts)
            self.assertPvpNeutral(turn.facts)

    def test_pvp_hint_with_single_number_left(self):
        data = self.pvp_data(bomb=42)
        data["low"], data["high"] = 42, 42
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertIn("42", turn.facts)
        self.assertIn("只能猜它并出局", turn.facts)
        self.assertPvpNeutral(turn.facts)

    def test_pvp_hint_after_finish_and_stop_is_friendly_and_noop(self):
        data = self.pvp_data(bomb=30)
        self.game.advance(data, "30", self.rng)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(data, before)
        self.assertIn("结束", turn.facts)
        stopped = self.solo_data(bomb=30)
        self.game.concede(stopped)
        before = copy.deepcopy(stopped)
        turn = self.game.hint(stopped)
        self.assertFalse(turn.finished)
        self.assertEqual(stopped, before)
        self.assertIn("收起", turn.facts)

    def test_pvp_describe_action_follows_both_seats(self):
        data = self.pvp_data(bomb=50)
        self.assertEqual(self.game.describe_action(data, "40"), "阿明（先手）猜 40")
        self.assertEqual(self.game.describe_action(data, '{"number": 40}'), "阿明（先手）猜 40")
        self.game.advance(data, "30", self.rng)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(self.game.describe_action(data, "45"), "小月（后手）猜 45")
        self.assertIn("范围外", self.game.describe_action(data, "5"))
        self.assertIn("无效", self.game.describe_action(data, "abc"))
        self.assertIn("无效", self.game.describe_action(data, "50.0"))
        self.game.concede(data)
        self.assertIn("已结束", self.game.describe_action(data, "45"))
        self.assertPvpNeutral(self.game.describe_action(self.pvp_data(), "abc"))

    def test_pvp_public_and_scene_expose_only_public_state(self):
        data = self.pvp_data(bomb=73)
        self.game.advance(data, "40", self.rng)
        self.game.advance(data, "60", self.rng)
        view = self.game.public(data)
        self.assertEqual(set(view), PVP_PUBLIC_KEYS)
        self.assertEqual([item["seat"] for item in view["history"]], [0, 1])
        self.assertEqual([item["result"] for item in view["history"]], ["safe-low", "safe-low"])
        self.assertEqual((view["low"], view["high"], view["range_size"]), (61, 100, 40))
        self.assertEqual(view["guess_count"], 2)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["last_event"], {"seq": 2, "type": "safe", "seat": 1,
                                              "guess": 60, "result": "safe-low",
                                              "low": 61, "high": 100})
        self.assertNoSecretKeys(view)
        json.dumps(view, ensure_ascii=False)

        scene = self.game.scene_details(view)
        self.assertIsInstance(scene, dict)
        self.assertIs(scene["pvp"], True)
        self.assertEqual(scene["seat_names"], SEATS)
        self.assertEqual(scene["guess_count"], 2)
        self.assertEqual(scene["next"], "human")
        self.assertEqual(scene["status"], "playing")
        self.assertEqual(scene["outcome"], "")
        self.assertEqual(scene["range"], [61, 100])
        self.assertEqual(len(scene["recent_guesses"]), 2)
        for name in SEATS:
            self.assertIn(name, scene["summary"])
        self.assertIn("61～100", scene["summary"])
        self.assertIn("轮到 阿明 猜数", scene["summary"])
        self.assertIn("小月猜了 60", scene["last_action"])
        self.assertIn("猜低了", scene["last_action"])
        self.assertPvpNeutral(scene["summary"])
        self.assertPvpNeutral(scene["last_action"])
        self.assertNoSecretKeys(scene)
        json.dumps(scene, ensure_ascii=False)

    def test_pvp_scene_after_bomb_and_concede(self):
        hit = self.pvp_data(bomb=30)
        self.game.advance(hit, "50", self.rng)
        self.game.advance(hit, "30", self.rng)
        scene = self.game.scene_details(self.game.public(hit))
        self.assertEqual(scene["status"], "user_won")
        self.assertEqual(scene["outcome"], "user_won")
        self.assertIn("小月 猜中炸弹出局", scene["summary"])
        self.assertIn("阿明 赢下这局", scene["summary"])
        self.assertIn("小月猜了 30，正中炸弹", scene["last_action"])
        self.assertPvpNeutral(scene["summary"])
        self.assertNotIn("bomb", scene)

        forfeit = self.pvp_data(bomb=30)
        self.game.concede(forfeit)
        scene = self.game.scene_details(self.game.public(forfeit))
        self.assertEqual(scene["outcome"], "bot_won")
        self.assertIn("阿明 认输", scene["summary"])
        self.assertIn("小月 赢下这局", scene["summary"])
        self.assertIn("阿明认输了", scene["last_action"])
        self.assertPvpNeutral(scene["summary"])

    def test_pvp_scene_after_stopped_status_is_neutral(self):
        data = self.pvp_data(bomb=30)
        data["status"] = "stopped"
        scene = self.game.scene_details(self.game.public(data))
        self.assertEqual(scene["status"], "stopped")
        self.assertEqual(scene["outcome"], "stopped")
        self.assertIn("未分胜负", scene["summary"])
        self.assertPvpNeutral(scene["summary"])

    def test_pvp_missing_or_malformed_seat_names_fall_back_safely(self):
        for names in (None, [], ["", 5], ["  ", "小明"], "bad", ["", ""]):
            data = self.pvp_data(seed=1)
            data.pop("seat_names", None)
            if names is not None:
                data["seat_names"] = names
            view = self.game.public(data)
            self.assertIs(view["pvp"], True)
            self.assertEqual(len(view["seat_names"]), 2)
            self.assertTrue(all(isinstance(name, str) and name for name in view["seat_names"]))
            self.assertEqual(view["seat_names"][0], "玩家 1")
            turn = self.game.opening(data)
            self.assertTrue(turn.generated)
            self.assertIn(view["seat_names"][0], turn.facts)
            self.assertIn(view["seat_names"][1], turn.facts)
            self.assertPvpNeutral(turn.facts)
            reply = self.game.advance(data, "20", self.rng)
            self.assertFalse(reply.finished)
            self.assertIn(view["seat_names"][0], reply.facts)
            concede = self.game.concede(data)
            self.assertEqual(concede.outcome, "user_won")
            self.assertIn("认输了", concede.facts)
            self.assertIn(view["seat_names"][0], concede.facts)
            self.assertIn(view["seat_names"][1], concede.facts)
            scene = self.game.scene_details(self.game.public(data))
            self.assertEqual(scene["seat_names"], view["seat_names"])
            self.assertEqual(len(scene["seat_names"]), 2)

    def test_pvp_flags_survive_start_restart_play_hint_and_concede(self):
        data = self.pvp_data(bomb=80)
        expected = {"pvp": True, "seat_names": SEATS}
        for key, value in expected.items():
            self.assertEqual(data[key], value)
        self.game.advance(data, "40", self.rng)
        self.game.hint(data)
        self.game.advance(data, "60", self.rng)
        self.game.concede(data)
        for key, value in expected.items():
            self.assertEqual(data[key], value, key)
        restarted = self.game.restart({"pvp": True, "seat_names": SEATS}, random.Random(6), self.game.public(data))
        for key, value in expected.items():
            self.assertEqual(restarted[key], value, key)
        self.assertEqual(restarted["status"], "playing")
        self.assertEqual(restarted["history"], [])

    def test_pvp_outcome_mapping_table(self):
        # (set up so that...) seat 0 guesses its own bomb -> seat 1 wins.
        hit0 = self.pvp_data(bomb=25)
        turn = self.game.advance(hit0, "25", self.rng)
        self.assertEqual((turn.outcome, hit0["next"]), ("bot_won", "ai"))
        # seat 1 guesses its own bomb -> seat 0 wins.
        hit1 = self.pvp_data(bomb=25)
        self.game.advance(hit1, "50", self.rng)
        turn = self.game.advance(hit1, "25", self.rng)
        self.assertEqual((turn.outcome, hit1["next"]), ("user_won", "human"))
        # seat 0 concedes -> seat 1 wins.
        c0 = self.pvp_data(bomb=25)
        turn = self.game.concede(c0)
        self.assertEqual((turn.outcome, c0["next"]), ("bot_won", "ai"))
        # seat 1 concedes -> seat 0 wins.
        c1 = self.pvp_data(bomb=25)
        self.game.advance(c1, "50", self.rng)
        turn = self.game.concede(c1)
        self.assertEqual((turn.outcome, c1["next"]), ("user_won", "human"))


# ================================================================ public projection
class PublicProjectionTests(NumberBombBase):
    def test_public_keys_exact_solo_and_pvp(self):
        self.assertEqual(set(self.game.public(self.solo_data())), SOLO_PUBLIC_KEYS)
        self.assertEqual(set(self.game.public(self.pvp_data())), PVP_PUBLIC_KEYS)

    def test_public_never_has_secret_keys_through_a_full_game(self):
        data = self.pvp_data(bomb=64)
        rng = random.Random(7)
        for _ in range(200):
            view = self.game.public(data)
            self.assertNoSecretKeys(view)
            self.assertNotIn("bomb", view)
            serialized = json.dumps(view, ensure_ascii=False)
            self.assertNotIn('"bomb":', serialized)
            self.assertNotIn('"rng":', serialized)
            if data["status"] == "playing":
                for item in view["history"]:
                    self.assertNotEqual(item["result"], "bomb")
                self.assertNotEqual(view["last_event"].get("result"), "bomb")
                self.assertNotEqual(view["last_event"].get("type"), "bomb")
                if view["history"]:
                    self.assertNotEqual(view["history"][-1]["guess"], data["bomb"])
            if data["status"] != "playing":
                break
            low, high = data["low"], data["high"]
            choice = rng.choice([low, high, (low + high) // 2])
            if choice == data["bomb"]:
                choice = low if low != data["bomb"] else high
            self.game.advance(data, str(choice), rng)
        # Seat 0 (human side) guesses on odd counts: hitting the bomb there is
        # a seat-1 win (bot_won); seat 1 hitting it is a seat-0 win (user_won).
        self.assertEqual(data["status"], "bot_won" if data["guess_count"] % 2 == 1 else "user_won")

    def test_public_history_is_a_deep_copy_with_allowlisted_fields(self):
        data = self.pvp_data(bomb=80)
        self.game.advance(data, "40", self.rng)
        self.game.advance(data, "60", self.rng)
        view = self.game.public(data)
        before = copy.deepcopy(data)
        self.assertEqual(set(view["history"][-1]), HISTORY_KEYS)
        view["history"][-1]["guess"] = 1
        view["history"].append({"seq": 99, "seat": 0, "guess": 2, "result": "bomb"})
        view["range"].append(999)
        view["last_event"]["seq"] = 999
        view["range"][0] = 0
        # The private dict is untouched by any mutation of the public view.
        self.assertEqual(data, before)
        fresh = self.game.public(data)
        self.assertEqual(fresh["history"][-1]["guess"], 60)
        self.assertEqual(fresh["range"], [61, 100])
        self.assertEqual(fresh["last_event"]["seq"], 2)
        self.assertIsNot(fresh["history"], data["history"])
        self.assertIsNot(fresh["history"][-1], data["history"][-1])

    def test_public_history_entry_fields_and_values(self):
        data = self.pvp_data(bomb=50)
        self.game.advance(data, "40", self.rng)   # safe-low -> [41, 50]
        self.game.advance(data, "45", self.rng)   # safe-low -> [46, 50]
        self.game.advance(data, "50", self.rng)   # bomb -> bot_won
        view = self.game.public(data)
        self.assertEqual(len(view["history"]), 3)
        for entry in view["history"]:
            self.assertEqual(set(entry), HISTORY_KEYS)
            self.assertIs(type(entry["seq"]), int)
            self.assertIn(entry["seat"], (0, 1))
            self.assertIn(entry["result"], ("safe-high", "safe-low", "bomb"))
            self.assertTrue(1 <= entry["guess"] <= 100)
            self.assertTrue(1 <= entry["low"] <= entry["high"] <= 100)
        self.assertEqual([e["seat"] for e in view["history"]], [0, 1, 0])
        self.assertEqual([e["result"] for e in view["history"]], ["safe-low", "safe-low", "bomb"])
        self.assertEqual(view["history"][-1]["low"], 46)
        self.assertEqual(view["history"][-1]["high"], 100)
        self.assertEqual(view["history"][-1]["guess"], 50)
        self.assertEqual(view["history"][-1]["seq"], 3)

    def test_public_last_event_shapes(self):
        data = self.solo_data(bomb=50)
        self.assertEqual(self.game.public(data)["last_event"], {"seq": 0, "type": "start"})
        self.game.advance(data, "20", self.rng)
        event = self.game.public(data)["last_event"]
        self.assertEqual(event, {"seq": 1, "type": "safe", "seat": 0, "guess": 20,
                                 "result": "safe-low", "low": 21, "high": 100})
        self.assertEqual(set(event), {"seq", "type", "seat", "guess", "result", "low", "high"})
        self.game.advance(data, "21", self.rng)  # AI guess? no: next is ai -> rejected
        self.assertEqual(self.game.public(data)["last_event"], event)
        asyncio.run(self.game.ai_turn(data, self.rng, forbidden_model))
        event = self.game.public(data)["last_event"]
        self.assertEqual(event["type"], "safe")
        self.assertEqual(event["seat"], 1)
        self.assertEqual(event["result"], "safe-high" if event["guess"] > 50 else "safe-low")

        bomb = self.pvp_data(bomb=50)
        self.game.advance(bomb, "50", self.rng)
        event = self.game.public(bomb)["last_event"]
        self.assertEqual(event["type"], "bomb")
        self.assertEqual(event["result"], "bomb")
        self.assertEqual(event["seat"], 0)
        self.assertEqual(event["guess"], 50)

        stopped = self.solo_data(bomb=50)
        self.game.concede(stopped)
        self.assertEqual(self.game.public(stopped)["last_event"], {"seq": 1, "type": "stopped"})

        conceded = self.pvp_data(bomb=50)
        self.game.concede(conceded)
        event = self.game.public(conceded)["last_event"]
        self.assertEqual(event["type"], "concede")
        self.assertEqual(event["seat"], 0)
        self.assertEqual(event["outcome"], "bot_won")
        self.assertEqual(event, {"seq": 1, "type": "concede", "seat": 0, "outcome": "bot_won"})

    def test_public_outcome_status_finished_mapping(self):
        playing = self.game.public(self.solo_data(bomb=50))
        self.assertEqual((playing["status"], playing["outcome"], playing["finished"]), ("playing", "", False))
        won = self.solo_data(bomb=50)
        self.game.advance(won, "50", self.rng)
        self.assertEqual((self.game.public(won)["status"], self.game.public(won)["outcome"],
                          self.game.public(won)["finished"]), ("bot_won", "bot_won", True))
        stopped = self.solo_data(bomb=50)
        self.game.concede(stopped)
        view = self.game.public(stopped)
        self.assertEqual((view["status"], view["outcome"], view["finished"]), ("stopped", "stopped", True))
        pvp_won = self.pvp_data(bomb=50)
        self.game.advance(pvp_won, "50", self.rng)
        view = self.game.public(pvp_won)
        self.assertEqual((view["status"], view["outcome"], view["finished"]), ("bot_won", "bot_won", True))

    def test_public_range_size_and_guess_count_consistency(self):
        data = self.pvp_data(bomb=90)
        for guess in (50, 75, 80, 85):
            view = self.game.public(data)
            self.assertEqual(view["range"], [view["low"], view["high"]])
            self.assertEqual(view["range_size"], view["high"] - view["low"] + 1)
            self.assertEqual(view["range_size"], view["high"] - view["low"] + 1)
            self.assertEqual(view["guess_count"], self.game.public(data)["history_total"])
            self.assertEqual(view["guess_count"], len(data["history"]))
            self.game.advance(data, str(guess), self.rng)
        self.assertEqual(self.game.public(data)["low"], 86)
        self.assertEqual(self.game.public(data)["high"], 100)

    def test_public_rules_match_instructions(self):
        for data in (self.solo_data(), self.pvp_data()):
            view = self.game.public(data)
            self.assertEqual(view["rules"], self.game.instructions(data))

    def test_scene_solo_states_and_no_leak(self):
        data = self.solo_data(bomb=50)
        scene = self.game.scene_details(self.game.public(data))
        self.assertIn("轮到用户猜数", scene["summary"])
        self.assertIn("尚未分胜负", scene["summary"])
        self.assertNotIn("pvp", scene)
        self.assertEqual(scene["outcome"], "")
        self.assertEqual(scene["guess_count"], 0)
        self.assertNotIn(str(data["bomb"]), scene["summary"])

        self.game.advance(data, "20", self.rng)
        scene = self.game.scene_details(self.game.public(data))
        self.assertIn("用户猜了 20", scene["last_action"])
        self.assertIn("猜低了", scene["last_action"])
        self.assertIn("轮到AI伙伴猜数", scene["summary"])
        self.assertIn("最近一次", scene["summary"])

        asyncio.run(self.game.ai_turn(data, self.rng, forbidden_model))
        scene = self.game.scene_details(self.game.public(data))
        self.assertIn("AI伙伴猜了", scene["last_action"])
        self.assertIn("轮到用户猜数", scene["summary"])

        win = self.solo_data(bomb=10)
        win["low"], win["high"], win["next"] = 10, 10, "ai"
        asyncio.run(self.game.ai_turn(win, self.rng, forbidden_model))
        scene = self.game.scene_details(self.game.public(win))
        self.assertEqual(scene["outcome"], "user_won")
        self.assertIn("伙伴猜中炸弹出局，用户赢下这局", scene["summary"])
        self.assertNotIn("pvp", scene)

        lose = self.solo_data(bomb=50)
        self.game.advance(lose, "50", self.rng)
        scene = self.game.scene_details(self.game.public(lose))
        self.assertEqual(scene["outcome"], "bot_won")
        self.assertIn("用户猜中炸弹出局，AI伙伴赢下这局", scene["summary"])
        self.assertIn("正中炸弹", scene["last_action"])

        stop = self.solo_data(bomb=50)
        self.game.concede(stop)
        scene = self.game.scene_details(self.game.public(stop))
        self.assertEqual(scene["outcome"], "stopped")
        self.assertIn("已收起", scene["summary"])
        self.assertIn("主动收起", scene["last_action"])
        self.assertNotIn(str(stop["bomb"]), scene["summary"])

    def test_scene_tolerates_missing_or_corrupt_views(self):
        for view in (None, {}, [], "x", 5, True, {"status": "weird"}, {"low": "x", "high": None},
                     {"low": 90, "high": 10}, {"status": "user_won"},
                     {"pvp": True, "status": "bot_won", "history": "x", "last_event": []}):
            scene = self.game.scene_details(view)
            if view in (None, {}, [], "x", 5, True):
                self.assertIsNone(scene, repr(view))
            else:
                self.assertIsInstance(scene, dict, repr(view))
                self.assertIn("summary", scene)
                json.dumps(scene, ensure_ascii=False)
                self.assertNoSecretKeys(scene)

    def test_public_survives_corrupt_state(self):
        for data in (None, {}, [], "x", 5, True,
                     {"bomb": "x"}, {"bomb": 50, "low": "a", "high": 100},
                     {"bomb": 50, "low": 60, "high": 40, "next": "human", "status": "playing"},
                     {"bomb": 50, "low": 1, "high": 100, "next": "weird", "status": "weird",
                      "history": "not-a-list", "last_event": 42, "guess_count": "x"}):
            view = self.game.public(data)
            self.assertEqual(set(view), SOLO_PUBLIC_KEYS)
            self.assertEqual((view["low"], view["high"], view["range"]), (1, 100, [1, 100]))
            self.assertEqual(view["history"], [])
            self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
            self.assertEqual(view["next"], "human")
            self.assertEqual(view["status"], "playing")
            self.assertEqual(view["outcome"], "")
            self.assertFalse(view["finished"])
            self.assertEqual(view["guess_count"], 0)
            self.assertIsInstance(view["rules"], str)
            self.assertNoSecretKeys(view)
            json.dumps(view, ensure_ascii=False)

    def test_public_filters_poisoned_history_and_event_fields(self):
        data = self.solo_data(bomb=50)
        data["history"] = [
            None, "x", 42,
            {"seq": -3, "seat": 5, "guess": 50, "result": "bomb"},
            {"seq": 1, "seat": 0, "guess": 20, "result": "safe-low", "low": 21, "high": 100, "bomb": 50},
            {"seq": 2, "seat": 1, "guess": 0, "result": "safe-high"},
            {"seq": 3, "seat": 1, "guess": 30, "result": "weird"},
            {"seq": 4, "seat": 0, "guess": 25, "result": "safe-low", "low": "x", "high": 100},
        ]
        data["last_event"] = {"seq": "x", "type": "safe", "seat": 9, "guess": 25,
                              "result": "safe-low", "low": 26, "high": 100, "bomb": 50}
        view = self.game.public(data)
        self.assertEqual(len(view["history"]), 2)
        self.assertEqual(view["history"][0], {"seq": 1, "seat": 0, "guess": 20,
                                              "result": "safe-low", "low": 21, "high": 100})
        self.assertEqual(view["history"][1], {"seq": 4, "seat": 0, "guess": 25,
                                              "result": "safe-low"})
        self.assertNoSecretKeys(view)
        self.assertNotIn("bomb", view["last_event"])
        self.assertEqual(view["last_event"], {"seq": 0, "type": "safe", "guess": 25,
                                              "result": "safe-low", "low": 26, "high": 100})


# ==================================================================== robustness
class RobustnessTests(NumberBombBase):
    def test_advance_rejects_corrupt_states_without_mutating(self):
        bad_states = [
            None, {}, [], "x", 5,
            {"bomb": 50},
            {"bomb": "50", "low": 1, "high": 100, "next": "human", "status": "playing"},
            {"bomb": True, "low": 1, "high": 100, "next": "human", "status": "playing"},
            {"bomb": 0, "low": 1, "high": 100, "next": "human", "status": "playing"},
            {"bomb": 101, "low": 1, "high": 100, "next": "human", "status": "playing"},
            {"bomb": 50, "low": 60, "high": 40, "next": "human", "status": "playing"},
            {"bomb": 50, "low": 1, "high": 49, "next": "human", "status": "playing"},
            {"bomb": 50, "low": 1, "high": 100, "next": "weird", "status": "playing"},
            {"bomb": 50, "low": 1, "high": 100, "next": "human", "status": "weird"},
        ]
        for data in bad_states:
            before = copy.deepcopy(data)
            turn = self.game.advance(data, "50", self.rng)
            self.assertIsInstance(turn, Turn, repr(data))
            self.assertFalse(turn.finished, repr(data))
            self.assertTrue(turn.generated)
            self.assertEqual(data, before, repr(data))

    def test_ai_turn_rejects_corrupt_states_safely(self):
        for data in (None, {}, {"bomb": 50}, {"pvp": True}, {"pvp": True, "bomb": "x"}):
            before = copy.deepcopy(data)
            turn = asyncio.run(self.game.ai_turn(data, self.rng, forbidden_model))
            self.assertIsInstance(turn, Turn)
            self.assertEqual(data, before)
            if isinstance(data, dict) and data.get("pvp") is True:
                self.assertFalse(turn.finished)

    def test_concede_and_hint_and_opening_tolerate_corrupt_state(self):
        for data in (None, {}, [], "x", 5, {"bomb": "x"}, {"bomb": 50, "low": 1, "high": 100}):
            before = copy.deepcopy(data)
            for method in (self.game.concede, self.game.hint):
                turn = method(data)
                self.assertIsInstance(turn, Turn, repr(data))
                self.assertTrue(turn.generated)
                self.assertEqual(data, before, repr(data))
            opening = self.game.opening(data)
            self.assertIsInstance(opening, Turn)
            self.assertTrue(opening.facts)
            self.assertFalse(opening.finished)
            self.assertEqual(data, before, repr(data))
            self.assertIsInstance(self.game.instructions(data), str)

    def test_describe_action_tolerates_corrupt_state_and_payloads(self):
        for data in (None, {}, "x", {"bomb": "x"}, {"status": "weird"}):
            for text in ("abc", "", "50", '{"number": 50}', {"number": 50}):
                result = self.game.describe_action(data, text)
                self.assertIsInstance(result, str)
                self.assertTrue(result)
        self.assertIn("无效", self.game.describe_action(None, "abc"))
        self.assertIn("已结束", self.game.describe_action({"status": "user_won"}, "50"))

    def test_state_is_json_round_trippable_mid_game(self):
        data = self.pvp_data(bomb=73)
        self.game.advance(data, "40", self.rng)
        self.game.advance(data, "60", self.rng)
        cloned = json.loads(json.dumps(data, ensure_ascii=False))
        self.assertEqual(cloned, data)
        self.assertNotIn("tuple", json.dumps(cloned))
        turn = self.game.advance(cloned, "70", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(cloned["low"], 71)
        self.assertEqual(cloned["next"], "ai")
        self.assertEqual(cloned["history"][-1]["low"], 71)
        self.assertEqual(cloned["history"][-1]["seat"], 0)
        view = self.game.public(cloned)
        self.assertEqual(view["history"], self.game.public(cloned)["history"])
        self.assertEqual(view["history"][-1]["guess"], 70)
        self.assertEqual(view["low"], 71)
        json.dumps(view, ensure_ascii=False)

    def test_public_json_serializable_after_every_event(self):
        data = self.pvp_data(bomb=61)
        steps = 0
        while data["status"] == "playing" and steps < 200:
            steps += 1
            view = self.game.public(data)
            json.dumps(view, ensure_ascii=False)
            scene = self.game.scene_details(view)
            json.dumps(scene, ensure_ascii=False)
            self.assertIn("summary", scene)
            if data["status"] != "playing":
                break
            low, high = data["low"], data["high"]
            guess = low if low != data["bomb"] else high
            self.game.advance(data, str(guess), self.rng)
        self.assertNotEqual(data["status"], "playing")
        final_scene = self.game.scene_details(self.game.public(data))
        self.assertEqual(final_scene["outcome"], data["status"])
        json.dumps(final_scene, ensure_ascii=False)

    def test_restart_after_json_roundtrip(self):
        data = self.pvp_data(bomb=61)
        self.game.advance(data, "20", self.rng)
        restored = json.loads(json.dumps(data, ensure_ascii=False))
        previous = self.game.public(restored)
        fresh = self.game.restart({"pvp": True, "seat_names": SEATS}, random.Random(12), previous)
        self.assertIs(fresh["pvp"], True)
        self.assertEqual(fresh["seat_names"], SEATS)
        self.assertEqual(fresh["history"], [])
        self.assertEqual(fresh["low"], 1)
        self.assertEqual(fresh["high"], 100)
        self.assertEqual(fresh["status"], "playing")

    def test_random_pvp_games_keep_invariants(self):
        for seed in range(20):
            rng = random.Random(seed * 7 + 1)
            data = self.pvp_data(bomb=rng.randint(1, 100), seed=seed)
            guard = 0
            while data["status"] == "playing" and guard < 150:
                guard += 1
                low, high = data["low"], data["high"]
                guess = rng.randint(low, high)
                before_count = data["guess_count"]
                turn = self.game.advance(data, str(guess), rng)
                self.assertInvariants(data)
                self.assertEqual(data["guess_count"], before_count + 1)
                self.assertEqual(turn.finished, data["status"] != "playing")
                if data["status"] == "playing":
                    self.assertIn(turn.outcome, ("",))
                    self.assertEqual(data["last_event"]["seat"], (data["guess_count"] - 1) % 2)
                    self.assertEqual(data["history"][-1]["seat"], (data["guess_count"] - 1) % 2)
            self.assertNotEqual(data["status"], "playing", f"seed {seed}")
            view = self.game.public(data)
            self.assertTrue(view["finished"])
            self.assertEqual(view["outcome"], data["status"])
            self.assertIs(view["pvp"], True)
            self.assertEqual(view["seat_names"], SEATS)
            self.assertNoSecretKeys(view)
            json.dumps(view, ensure_ascii=False)

    def test_corrupt_private_counters_are_repaired_by_the_next_guess(self):
        data = self.solo_data(bomb=70)
        data["guess_count"] = -5
        data["seq"] = "bad"
        data["history"] = "not-a-list"
        turn = self.game.advance(data, "30", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["guess_count"], 1)
        self.assertEqual(data["seq"], 1)
        self.assertEqual(len(data["history"]), 1)
        self.assertEqual(data["history"][-1]["seq"], 1)
        self.assertEqual((data["low"], data["high"], data["next"]), (31, 100, "ai"))

    def test_advance_never_mutates_rng_argument(self):
        data = self.solo_data(bomb=70)
        rng = RecordingRng(default=99)
        self.game.advance(data, "30", rng)
        self.game.advance(data, "abc", rng)
        self.assertEqual(rng.calls, [])
        self.game.advance(data, "99", rng)
        self.assertEqual(rng.calls, [])

    def test_hint_never_consumes_rng_or_mutates(self):
        data = self.pvp_data(bomb=70)
        rng = RecordingRng(default=70)
        before = copy.deepcopy(data)
        for _ in range(5):
            self.game.hint(data)
        self.assertEqual(data, before)
        self.assertEqual(rng.calls, [])
        data = self.solo_data(bomb=70)
        before = copy.deepcopy(data)
        for _ in range(5):
            self.game.hint(data)
        self.assertEqual(data, before)

    def test_undefined_public_viewer_argument_is_safe(self):
        data = self.pvp_data(bomb=70)
        self.assertEqual(self.game.public(data, "ai"), self.game.public(data, "human"))
        self.assertEqual(self.game.public(data, None), self.game.public(data))
        self.assertEqual(self.game.public(data, "spectator"), self.game.public(data))


# ======================================================================= frontend
class FrontendAssetTests(unittest.TestCase):
    def setUp(self):
        self.js_path = WEB / "games" / "number-bomb.js"
        self.css_path = WEB / "games-number-bomb.css"
        self.js = self.js_path.read_text(encoding="utf-8") if self.js_path.exists() else ""
        self.css = self.css_path.read_text(encoding="utf-8") if self.css_path.exists() else ""

    def test_frontend_files_exist_and_are_non_trivial(self):
        self.assertTrue(self.js_path.is_file(), self.js_path)
        self.assertTrue(self.css_path.is_file(), self.css_path)
        self.assertGreater(len(self.js), 2000)
        self.assertGreater(len(self.css), 2000)

    def test_js_is_an_es_module_that_only_imports_ui(self):
        self.assertRegex(self.js, r'import\s*\{\s*el\s*\}\s*from\s*"\.\./ui\.js"')
        imports = [line.strip() for line in self.js.splitlines() if line.strip().startswith("import ")]
        self.assertEqual(len(imports), 1, imports)
        self.assertNotIn("require(", self.js)
        self.assertNotIn("fetch(", self.js)
        self.assertNotIn("XMLHttpRequest", self.js)

    def test_js_only_submits_through_api_move(self):
        self.assertIn("api.move(", self.js)
        for forbidden in ("api.action", "api.request", "send(", "WebSocket", "EventSource",
                          ".view.bomb", "view.bomb", "view['bomb']", 'view["bomb"]'):
            self.assertNotIn(forbidden, self.js, forbidden)

    def test_js_handles_pvp_contract_fields_and_keyboard(self):
        for token in ("pvp", "my_turn", "spectator", "seat_names", "my_seat",
                      "turn_seat", "winner_seat", "myTurnNow", "addEventListener",
                      "keydown", "Enter", "aria-live", "inputmode", "api.move({ number"):
            self.assertIn(token, self.js, token)

    def test_css_is_nb_prefixed_and_has_no_external_assets(self):
        self.assertIn(".nb-stage", self.css)
        self.assertNotRegex(self.css, r"https?://")
        self.assertNotIn("@import", self.css)
        self.assertNotIn("url(", self.css)
        # Every top-level rule selector starts with the .nb- prefix (or a
        # :has() wrapper anchoring the stage in the shared room layout).
        stripped = re.sub(r"/\*.*?\*/", "", self.css, flags=re.S)
        stripped = re.sub(
            r"@keyframes\s+[^{]+\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", stripped, flags=re.S
        )
        for match in re.finditer(r"(?:^|\n)[ \t]*([^\s{}@][^{}]*?)\s*\{", stripped):
            selector = match.group(1).strip()
            if not selector:
                continue
            for part in selector.split(","):
                part = part.strip()
                if not part:
                    continue
                self.assertTrue(
                    part.startswith(".nb-") or part.startswith(".game-view:has(.nb-stage)")
                    or part.startswith(".room-card:has(.nb-stage)"),
                    f"unprefixed selector: {part[:80]}",
                )
        self.assertIn("prefers-reduced-motion", self.css)
        self.assertIn("@container", self.css)
        self.assertIn("container-type", self.css)

    def test_css_respects_motion_and_mobile_ergonomics(self):
        self.assertIn("prefers-reduced-motion", self.css)
        self.assertRegex(self.css, r"@container\s+nb-stage")
        self.assertRegex(self.css, r"max-height")
        self.assertIn("touch-action", self.css + self.js)

    def test_js_esm_syntax_parses_when_node_is_available(self):
        node = shutil.which("node")
        if not node:
            candidates = [
                Path(r"C:\Users\19721\.dsh\dsh-runtimes\dsh-next-primary-runtime\dependencies\node\bin\node.exe"),
            ]
            node = next((str(path) for path in candidates if path.is_file()), None)
        if not node:
            self.skipTest("node is not available for the ESM syntax check")
        result = subprocess.run(
            [node, "--input-type=module", "--check"],
            input=self.js, text=True, capture_output=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
