"""Rules, projection, solo AI and PvP contract tests for 记忆对决.

Only the standard library is used.  Seat 0 is the game's existing ``human``
side (first mover) and seat 1 is the existing ``ai`` side (second mover); in a
solo room the latter is driven by the local memory AI.  All PvP checks here are
pure game-level checks (the multi-player room shell is owned by ``test_multi``).
"""

import asyncio
import copy
import json
import random
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_play_together.framework import committed_scene, pvp_turn_state  # noqa: E402
from astrbot_plugin_play_together.game_api import PUZZLE_GAMES, Game  # noqa: E402
from astrbot_plugin_play_together.memory_duel import (  # noqa: E402
    AI_DELAY,
    COLS,
    PUBLIC_KEYS,
    PVP_PUBLIC_KEYS,
    ROWS,
    SYMBOLS,
    TOTAL_CARDS,
    TOTAL_PAIRS,
    MemoryDuelGame,
    parse_pick,
    position,
)

CARD_KEYS = {"index", "row", "col", "state", "symbol"}
CARD_STATES = {"hidden", "open", "mismatch", "matched"}
MISMATCH_KEYS = {"seq", "indices", "symbols", "actor"}
SOLO_RESTART_KEYS = {
    "cards", "matched", "seen", "open", "scores", "next", "status", "moves", "flips",
    "pairs_found", "last_mismatch", "last_event", "event_seq", "hint", "hint_count",
}

# Two adjacent cards of every symbol: 0-1 春, 2-3 夏, ... 14-15 菊.
DECK = ["春", "春", "夏", "夏", "秋", "秋", "冬", "冬", "梅", "梅", "兰", "兰", "竹", "竹", "菊", "菊"]
# Pairs split across the board: 春 at 0/2, 夏 at 1/3, 秋 at 4/6, 冬 at 5/7, ...
DECK_TRAP = ["春", "夏", "春", "夏", "秋", "冬", "秋", "冬", "梅", "兰", "梅", "兰", "竹", "菊", "竹", "菊"]
NAMES = ("阿黑", "小白")

BAD_MOVES = (
    "", "   ", "abc", "{}", "[]", "null", "true", "false", '"3"', "NaN", "Infinity",
    "-1", "16", "1.0", "03", "3 4", '{"index": null}', '{"index": true}', '{"index": false}',
    '{"index": "3"}', '{"index": 3.0}', '{"index": -1}', '{"index": 16}', '{"index": 17}',
    '{"index": 1e2}', '{"index": [3]}', '{"index": {"value": 3}}', '{"flip": 3}', '{"card": 3}',
    '{"index": 3} trailing', '{"index": 3,}', '{"index": 999999999999999999999999999999999999}',
    "{\"index\": " + "9" * 500 + "}", "[" * 100 + "]" * 100, '{"action": "pick"}',
    '{"action": "pick", "index": 3, "x": 1}', '{"action": "flip", "index": 3}',
    '{"row": 1}', '{"row": 1, "col": 2, "index": 3}', '{"row": true, "col": 1}',
    '{"row": 1.0, "col": 1}', '{"row": 4, "col": 0}', '{"row": 0, "col": 4}',
    '{"row": -1, "col": 0}', '{"row": "1", "col": 1}', '{"row": 0, "col": 0} extra',
    '{"index":0} {"index":1}',
    None, True, False, 3.0, [], ["3"], [3], (), {}, {"flip": 3}, {"index": None},
    {"index": True}, {"index": "3"}, {"index": 3.0}, {"index": -1}, {"index": 16},
    {"index": [3]}, {"action": "pick"}, {"action": "pick", "index": True},
    {"action": "flip", "index": 3}, {"row": 4, "col": 0}, {"row": 0, "col": 4},
    {"row": 1.0, "col": 1}, {"row": True, "col": 1}, b"3", bytearray(b"3"), object(),
)


async def no_speak(*args, **kwargs):
    return ""


class ShuffleProbe:
    """Records that start/restart really delegate the shuffle to the rng."""

    def __init__(self, seed=11):
        self.seen = []
        self._rng = random.Random(seed)

    def shuffle(self, items):
        self.seen.append(list(items))
        self._rng.shuffle(items)


class FirstChoiceRng:
    """Always takes the first candidate; records how large each pool was."""

    def __init__(self):
        self.pools = []

    def randrange(self, n):
        self.pools.append(n)
        return 0


class SeqRng:
    """Returns scripted pool positions, recording the pool sizes."""

    def __init__(self, picks):
        self.picks = list(picks)
        self.pools = []

    def randrange(self, n):
        value = self.picks.pop(0) if self.picks else 0
        self.pools.append((n, value))
        if not 0 <= value < n:
            raise AssertionError(f"scripted rng value {value} outside pool {n}")
        return value


def drain_ai(game, data, rng, limit=400):
    """Run scheduled solo AI flips until the human is to move or the game ends."""
    turns = []
    while data["status"] == "playing" and data["next"] == "ai" and len(turns) < limit:
        before = data["flips"]
        turn = asyncio.run(game.ai_turn(data, rng, no_speak))
        assert data["flips"] == before + 1, "each ai_turn call must flip exactly one card"
        turns.append(turn)
    return turns


def new_deck(game, cards=DECK, *, pvp=False, names=NAMES, seed=0):
    data = game.start({}, random.Random(seed))
    data["cards"] = list(cards)
    if pvp:
        data["pvp"] = True
        data["seat_names"] = list(names)
    return data


def flip(game, data, index, rng=None):
    return game.advance(data, {"index": index}, rng or random.Random(0))


def legal_indices(data):
    return [index for index in range(TOTAL_CARDS)
            if not data["matched"][index] and index != data["open"]]


def near_end(game, *, human, ai, next_side="human", pvp=False, remaining=(14, 15),
             names=NAMES, cards=DECK):
    """Build a consistent state with only ``remaining`` (one pair) left."""
    data = new_deck(game, cards, pvp=pvp, names=names)
    data["matched"] = [index not in remaining for index in range(TOTAL_CARDS)]
    data["seen"] = [True] * TOTAL_CARDS
    data["pairs_found"] = (TOTAL_CARDS - len(remaining)) // 2
    data["scores"] = {"human": human, "ai": ai}
    data["next"] = next_side
    data["open"] = None
    data["event_seq"] = 20
    data["moves"] = 8
    data["flips"] = 16
    data["last_event"] = {"seq": 20, "type": "match", "indices": [0, 1],
                          "symbol": cards[0], "actor": "human"}
    return data


def positions_in(text):
    """Extract every 第 r 行第 c 列 position mentioned in *text* as card indices."""
    found = []
    for row in range(ROWS):
        for col in range(COLS):
            token = f"第 {row + 1} 行第 {col + 1} 列"
            if token in text:
                found.append(row * COLS + col)
    return found


class MemoryDuelMetadataTests(unittest.TestCase):
    def setUp(self):
        self.game = MemoryDuelGame()

    def test_is_a_game_with_expected_metadata(self):
        self.assertIsInstance(self.game, Game)
        self.assertIsInstance(self.game, MemoryDuelGame)
        self.assertEqual(MemoryDuelGame.__name__, "MemoryDuelGame")
        self.assertEqual(self.game.name, "记忆对决")
        self.assertTrue(self.game.short_name)
        self.assertEqual(self.game.category, PUZZLE_GAMES)
        self.assertEqual(self.game.web_script, "games/memory-duel.js")
        self.assertIn("3", self.game.duration)
        self.assertIn("8", self.game.duration)
        self.assertTrue(self.game.description)
        self.assertEqual(self.game.AI_DELAY, AI_DELAY)

    def test_aliases_cover_required_terms(self):
        for term in ("记忆对决", "memory duel", "memoryduel", "翻牌对决", "记忆对战"):
            self.assertIn(term, self.game.aliases)
        self.assertTrue(all(isinstance(term, str) and term.strip() for term in self.game.aliases))

    def test_icon_is_single_character_and_unique_among_existing_games(self):
        self.assertEqual(len(self.game.icon), 1)
        used = set("♠◉四☰☯✦#✎塔▤◈兽连❖⊞✹◐▦▣⊡✧÷接图帥")
        self.assertNotIn(self.game.icon, used)

    def test_quick_messages_are_complete(self):
        messages = self.game.quick_messages
        self.assertGreaterEqual(len(messages), 4)
        labels = set()
        for label, prompt in messages:
            self.assertIsInstance(label, str)
            self.assertTrue(label.strip())
            self.assertIsInstance(prompt, str)
            self.assertTrue(prompt.strip())
            labels.add(label)
        self.assertEqual(len(labels), len(messages))

    def test_controls_are_custom_and_mode_aware(self):
        solo = self.game.controls(self.game.start({}, random.Random(1)))
        pvp = self.game.controls(new_deck(self.game, pvp=True))
        self.assertEqual(solo["type"], "custom")
        self.assertEqual(pvp["type"], "custom")
        self.assertTrue(solo["again_label"] and solo["concede_label"])
        self.assertTrue(pvp["again_label"] and pvp["concede_label"])
        self.assertNotIn("hint", solo)
        self.assertNotIn("pause", pvp)
        self.assertEqual(self.game.controls(None)["type"], "custom")

    def test_opening_solo_keeps_companion_wording(self):
        turn = self.game.opening(self.game.start({}, random.Random(1)))
        self.assertTrue(turn.generated)
        self.assertIn("你", turn.facts)
        self.assertIn("伙伴", turn.facts)
        self.assertIn("8 对", turn.facts)
        self.assertIn("先手", turn.facts)
        self.assertNotIn("席 0", turn.facts)

    def test_opening_pvp_is_neutral_and_names_both_seats(self):
        turn = self.game.opening(new_deck(self.game, pvp=True))
        self.assertTrue(turn.generated)
        for name in NAMES:
            self.assertIn(name, turn.facts)
        for forbidden in ("伙伴", "你", "我"):
            self.assertNotIn(forbidden, turn.facts)
        self.assertIn("先手", turn.facts)
        self.assertIn("席 0", turn.facts)

    def test_opening_pvp_falls_back_for_missing_seat_names(self):
        data = new_deck(self.game, pvp=True)
        data.pop("seat_names")
        turn = self.game.opening(data)
        self.assertIn("玩家 1", turn.facts)
        self.assertIn("玩家 2", turn.facts)

    def test_instructions_solo_covers_rules_and_protocol(self):
        text = self.game.instructions(self.game.start({}, random.Random(1)))
        for needle in ("你", "伙伴", "4×4", "16 张", "8 对", "继续", "user_won", "bot_won",
                       "draw", "index", "提示", "stopped", "不改变"):
            self.assertIn(needle, text)

    def test_instructions_pvp_is_neutral_and_names_both_seats(self):
        text = self.game.instructions(new_deck(self.game, pvp=True))
        for name in NAMES:
            self.assertIn(name, text)
        for needle in ("席 0", "席 1", "user_won", "bot_won", "draw", "提示", "认输", "不改变"):
            self.assertIn(needle, text)
        for forbidden in ("伙伴", "你", "我"):
            self.assertNotIn(forbidden, text)

    def test_public_rules_text_is_mode_appropriate(self):
        solo = self.game.public(self.game.start({}, random.Random(1)))["rules"]
        pvp = self.game.public(new_deck(self.game, pvp=True))["rules"]
        self.assertIn("你", solo)
        self.assertIn("伙伴", solo)
        for name in NAMES:
            self.assertIn(name, pvp)
        for forbidden in ("伙伴", "你", "我"):
            self.assertNotIn(forbidden, pvp)


class ParsingTests(unittest.TestCase):
    def setUp(self):
        self.game = MemoryDuelGame()

    def test_position_helper_is_row_major(self):
        self.assertEqual(position(0), "第 1 行第 1 列")
        self.assertEqual(position(5), "第 2 行第 2 列")
        self.assertEqual(position(15), "第 4 行第 4 列")

    def test_parse_accepts_all_documented_forms(self):
        cases = [
            ({"index": 0}, 0), ({"index": 15}, 15), ({"action": "pick", "index": 7}, 7),
            ({"row": 0, "col": 0}, 0), ({"row": 3, "col": 3}, 15), ({"row": 2, "col": 1}, 9),
            ({"row": 1, "col": 2}, 6), (0, 0), (15, 15), ("0", 0), (" 11 ", 11),
            ('{"index": 4}', 4), ('{"row": 1, "col": 1}', 5), ('{"action":"pick","index":2}', 2),
            ('  {"index": 12}  ', 12), ("7", 7), ("[3]", None),
        ]
        for payload, expected in cases:
            self.assertEqual(parse_pick(payload), expected, payload)

    def test_parse_rejects_every_malformed_payload(self):
        for payload in BAD_MOVES:
            self.assertIsNone(parse_pick(payload), repr(payload)[:80])

    def test_parse_rejects_bad_row_col_shapes(self):
        for payload in (
            {"row": 4, "col": 0}, {"row": 0, "col": 4}, {"row": -1, "col": 0},
            {"row": 1, "col": -1}, {"row": 1.0, "col": 0}, {"row": True, "col": 1},
            {"row": "1", "col": 1}, {"row": 1, "col": None}, {"row": 1},
            {"r": 1, "c": 1}, {"row": 1, "col": 1, "extra": 1},
        ):
            self.assertIsNone(parse_pick(payload), payload)

    def test_parse_rejects_unknown_action_and_extra_keys(self):
        for payload in (
            {"action": "flip", "index": 3}, {"action": "pick", "index": 3, "seat": 1},
            {"index": 3, "extra": 1}, {"flip": 3}, {"card": 3}, {"index": "3"},
            {"index": True}, {"action": "pick"},
        ):
            self.assertIsNone(parse_pick(payload), payload)

    def test_bad_payloads_leave_state_untouched_at_start_and_mid_turn(self):
        for stage in ("start", "open", "ai-turn"):
            data = new_deck(self.game, DECK)
            if stage != "start":
                flip(self.game, data, 0)
            if stage == "ai-turn":
                flip(self.game, data, 2)  # 春 vs 夏 -> mismatch, AI to move
                self.assertEqual(data["next"], "ai")
            for payload in BAD_MOVES:
                before = copy.deepcopy(data)
                turn = flip(self.game, data, payload)
                self.assertFalse(turn.finished, repr(payload)[:60])
                self.assertEqual(data, before, f"{stage}: {payload!r}"[:120])

    def test_describe_action_solo(self):
        data = new_deck(self.game, DECK)
        self.assertEqual(self.game.describe_action(data, {"index": 0}), "翻开第 1 行第 1 列的牌")
        self.assertEqual(self.game.describe_action(data, {"index": 0}), "翻开第 1 行第 1 列的牌")
        self.assertIn("位置无效", self.game.describe_action(data, "not-a-move"))
        flip(self.game, data, 0)
        self.assertEqual(self.game.describe_action(data, {"index": 0}), "又点了已经翻开的第 1 行第 1 列")
        self.assertEqual(self.game.describe_action(data, {"index": 1}), "翻开第 1 行第 2 列的牌")
        flip(self.game, data, 1)
        self.assertEqual(self.game.describe_action(data, {"index": 0}), "点了第 1 行第 1 列（已经配对）")

    def test_describe_action_pvp_uses_current_seat_name(self):
        data = new_deck(self.game, DECK_TRAP, pvp=True)
        self.assertEqual(self.game.describe_action(data, {"index": 0}), "阿黑翻开第 1 行第 1 列的牌")
        flip(self.game, data, 0)
        flip(self.game, data, 1)  # mismatch -> seat 1 to move
        self.assertEqual(data["next"], "ai")
        self.assertEqual(self.game.describe_action(data, {"index": 2}), "小白翻开第 1 行第 3 列的牌")
        self.assertIn("位置无效", self.game.describe_action(data, {"index": 99}))
        self.assertNotIn("伙伴", self.game.describe_action(data, {"index": 2}))


class PublicViewTests(unittest.TestCase):
    def setUp(self):
        self.game = MemoryDuelGame()

    def test_solo_public_has_exact_allowlisted_keys(self):
        view = self.game.public(self.game.start({}, random.Random(1)))
        self.assertEqual(set(view), set(PUBLIC_KEYS))
        self.assertEqual(len(view), 19)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertNotIn("pvp", view)
        self.assertNotIn("seat_names", view)
        self.assertNotIn("seat_scores", view)

    def test_pvp_public_adds_only_seat_fields(self):
        view = self.game.public(new_deck(self.game, pvp=True))
        self.assertEqual(set(view), set(PVP_PUBLIC_KEYS))
        self.assertEqual(set(view) - set(PUBLIC_KEYS), {"pvp", "seat_names", "seat_scores"})
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], list(NAMES))
        self.assertEqual(view["seat_scores"], [0, 0])

    def test_public_initial_state_hides_every_symbol(self):
        data = self.game.start({}, random.Random(7))
        view = self.game.public(data)
        self.assertEqual(len(view["cards"]), TOTAL_CARDS)
        symbols = {card["symbol"] for card in view["cards"]}
        self.assertEqual(symbols, {None})
        self.assertEqual({card["state"] for card in view["cards"]}, {"hidden"})
        serialized = json.dumps(view, ensure_ascii=False)
        for symbol in SYMBOLS:
            self.assertNotIn(symbol, serialized)
        self.assertEqual(view["open"], [])
        self.assertIsNone(view["open_index"])
        self.assertIsNone(view["last_mismatch"])
        self.assertIsNone(view["hint"])
        self.assertEqual(view["scores"], {"human": 0, "ai": 0})
        self.assertEqual(view["pairs_found"], 0)
        self.assertEqual(view["pairs_left"], TOTAL_PAIRS)
        self.assertEqual(view["total_pairs"], TOTAL_PAIRS)
        self.assertFalse(view["finished"])
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["turn"], "human")
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["last_event"]["type"], "start")

    def test_cards_have_exact_structure(self):
        view = self.game.public(new_deck(self.game, DECK, pvp=True))
        self.assertEqual(len(view["cards"]), 16)
        for index, card in enumerate(view["cards"]):
            self.assertEqual(set(card), CARD_KEYS)
            self.assertEqual(card["index"], index)
            self.assertEqual(card["row"], index // COLS)
            self.assertEqual(card["col"], index % COLS)
            self.assertIn(card["state"], CARD_STATES)

    def test_public_never_exposes_private_fields_or_secrets(self):
        data = new_deck(self.game, DECK, pvp=True)
        data["deck"] = list(data["cards"])
        data["rng"] = "secret-rng-state"
        data["ai_debug"] = {"nodes": 4999, "search": "secret-minimax-tree"}
        data["secret_seed"] = 987654321
        data["hint_count"] = 3
        view = self.game.public(data)
        serialized = json.dumps(view, ensure_ascii=False)
        for leaked in ("deck", "rng", "ai_debug", "secret_seed", "987654321", "4999",
                       "secret-minimax-tree", "event_seq", "hint_count", '"seen"'):
            self.assertNotIn(leaked, serialized)
        for key in ("deck", "rng", "ai_debug", "secret_seed", "event_seq", "hint_count", "seen"):
            self.assertNotIn(key, view)

    def test_public_does_not_mutate_state_and_returns_independent_copies(self):
        data = new_deck(self.game, DECK, pvp=True)
        flip(self.game, data, 0)
        flip(self.game, data, 2)  # mismatch -> public mismatch/last_event data
        before = copy.deepcopy(data)
        view = self.game.public(data)
        self.assertEqual(data, before)
        view["cards"][0]["symbol"] = "篡改"
        view["scores"]["human"] = 99
        view["seat_names"][0] = "篡改"
        view["matched"][0] = True
        view["open"].append(5)
        view["last_mismatch"]["indices"][0] = 9
        view["last_event"]["symbol"] = "篡改"
        self.assertEqual(data, before)
        fresh = self.game.public(data)
        self.assertEqual(fresh["cards"][0]["symbol"], DECK[0])

    def test_public_after_first_flip_reveals_only_that_card(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 5)
        view = self.game.public(data)
        visible = [card for card in view["cards"] if card["symbol"] is not None]
        self.assertEqual([card["index"] for card in visible], [5])
        self.assertEqual(visible[0]["state"], "open")
        self.assertEqual(visible[0]["symbol"], DECK[5])
        self.assertEqual(view["open"], [5])
        self.assertEqual(view["open_index"], 5)
        self.assertEqual(view["next"], "human")
        self.assertIsNone(view["last_mismatch"])
        # The other copy of the same symbol must still be hidden.
        other = [index for index in range(TOTAL_CARDS) if index != 5 and DECK[index] == DECK[5]][0]
        self.assertIsNone(view["cards"][other]["symbol"])
        self.assertEqual(view["last_event"]["type"], "first_flip")
        self.assertEqual(view["last_event"]["index"], 5)
        self.assertEqual(view["flips"], 1)
        self.assertEqual(view["moves"], 0)

    def test_public_after_match_reveals_only_the_matched_pair(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 2)
        flip(self.game, data, 3)
        view = self.game.public(data)
        visible = {card["index"]: card for card in view["cards"] if card["symbol"] is not None}
        self.assertEqual(set(visible), {2, 3})
        for index in (2, 3):
            self.assertEqual(visible[index]["state"], "matched")
            self.assertEqual(visible[index]["symbol"], "夏")
        self.assertEqual(view["open"], [])
        self.assertIsNone(view["open_index"])
        self.assertIsNone(view["last_mismatch"])
        self.assertEqual(view["scores"], {"human": 1, "ai": 0})
        self.assertEqual(view["pairs_found"], 1)
        self.assertEqual(view["pairs_left"], 7)
        self.assertEqual(view["matched"][2], True)
        self.assertEqual(view["matched"][3], True)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["last_event"]["type"], "match")
        self.assertEqual(view["last_event"]["indices"], [2, 3])
        self.assertEqual(view["moves"], 1)
        self.assertEqual(view["flips"], 2)

    def test_public_after_mismatch_shows_both_cards_until_next_flip(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0)
        flip(self.game, data, 2)  # 春 vs 夏
        view = self.game.public(data)
        visible = {card["index"]: card for card in view["cards"] if card["symbol"] is not None}
        self.assertEqual(set(visible), {0, 2})
        self.assertEqual(visible[0]["state"], "mismatch")
        self.assertEqual(visible[0]["symbol"], "春")
        self.assertEqual(visible[2]["state"], "mismatch")
        self.assertEqual(visible[2]["symbol"], "夏")
        self.assertEqual(view["open"], [0, 2])
        self.assertIsNone(view["open_index"])
        self.assertEqual(view["last_mismatch"]["indices"], [0, 2])
        self.assertEqual(view["last_mismatch"]["symbols"], ["春", "夏"])
        self.assertEqual(view["last_mismatch"]["actor"], "human")
        self.assertIsInstance(view["last_mismatch"]["seq"], int)
        self.assertEqual(view["last_mismatch"]["seq"], view["last_event"]["seq"])
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["scores"], {"human": 0, "ai": 0})
        self.assertEqual(view["pairs_found"], 0)
        self.assertEqual(view["last_event"]["type"], "mismatch")
        self.assertEqual(view["moves"], 1)
        self.assertEqual(view["flips"], 2)

        # The next flip (AI's) clears the mismatch and reveals only the new card.
        turn = asyncio.run(self.game.ai_turn(data, FirstChoiceRng(), no_speak))
        self.assertTrue(turn.facts)
        after = self.game.public(data)
        self.assertIsNone(after["last_mismatch"])
        visible_after = {card["index"] for card in after["cards"] if card["symbol"] is not None}
        self.assertEqual(len(visible_after), 1)
        self.assertEqual(list(visible_after)[0], after["open_index"])
        self.assertEqual(after["open"], [after["open_index"]])

    def test_public_finished_concede_hides_unmatched_faces(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0)
        flip(self.game, data, 1)  # match 0-1
        flip(self.game, data, 2)  # open 2
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        view = self.game.public(data)
        self.assertTrue(view["finished"])
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["open"], [])
        self.assertIsNone(view["open_index"])
        visible = {card["index"]: card for card in view["cards"] if card["symbol"] is not None}
        self.assertEqual(set(visible), {0, 1})
        self.assertTrue(all(card["state"] == "matched" for card in visible.values()))

    def test_public_open_fields_follow_match_and_turn_changes(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0)
        self.assertEqual(self.game.public(data)["open"], [0])
        self.assertEqual(self.game.public(data)["open_index"], 0)
        flip(self.game, data, 1)  # match -> same side continues
        view = self.game.public(data)
        self.assertEqual(view["open"], [])
        self.assertIsNone(view["open_index"])
        self.assertEqual(view["next"], "human")
        flip(self.game, data, 4)
        flip(self.game, data, 6)  # mismatch -> AI to move
        view = self.game.public(data)
        self.assertEqual(view["open"], [4, 6])
        self.assertIsNone(view["open_index"])
        self.assertEqual(view["next"], "ai")

    def test_public_corrupt_deck_and_flags_are_safe(self):
        cases = [
            {},
            {"cards": ["春"] * 3},
            {"cards": [None] * 16, "matched": [1] * 16},
            {"cards": ["春", 1] + ["夏"] * 14, "matched": ["yes"] * 16, "scores": "bad"},
            {"cards": ["春"] * 16, "matched": "nope", "scores": {"human": "3", "ai": True}},
            {"cards": {"0": "春"}, "matched": None, "open": "x", "last_mismatch": "x"},
        ]
        for raw in cases:
            view = self.game.public(raw)
            self.assertEqual(set(view), PUBLIC_KEYS)
            self.assertEqual(len(view["cards"]), 16)
            self.assertEqual({card["symbol"] for card in view["cards"]}, {None})
            self.assertEqual(view["scores"], {"human": 0, "ai": 0})
            self.assertEqual(view["status"], "playing")
            json.dumps(view, ensure_ascii=False)

    def test_public_invalid_data_argument_does_not_crash(self):
        for raw in (None, [], "bad", 3, True):
            view = self.game.public(raw)
            self.assertEqual(set(view), PUBLIC_KEYS)
            self.assertEqual(len(view["cards"]), 16)

    def test_public_corrupt_mismatch_is_rejected(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0)
        flip(self.game, data, 2)  # genuine mismatch 0,2; seen 0,2
        bad_mismatches = [
            {"seq": 2, "indices": [2, 2], "symbols": ["春", "春"]},
            {"seq": 2, "indices": [0, 1], "symbols": ["春", "春"]},  # invalid: same symbols
            {"seq": 2, "indices": [0, 16], "symbols": ["春", "夏"]},
            {"seq": 2, "indices": [0], "symbols": ["春"]},
            {"seq": 2, "indices": "0,2"},
            {"indices": [5, 6], "symbols": ["竹", "竹"]},  # hidden equal-symbol cards
            "not-a-dict",
        ]
        for raw in bad_mismatches:
            probe = copy.deepcopy(data)
            probe["last_mismatch"] = raw
            view = self.game.public(probe)
            self.assertIsNone(view["last_mismatch"], raw)
            visible = {card["index"] for card in view["cards"] if card["symbol"] is not None}
            self.assertEqual(visible, set(), f"corrupt mismatch leaked faces: {raw!r}")

        # A mismatch record pointing at already matched cards is ignored too.
        matched_probe = new_deck(self.game, DECK)
        flip(self.game, matched_probe, 0)
        flip(self.game, matched_probe, 1)  # match 0-1
        matched_probe["last_mismatch"] = {"seq": 5, "indices": [0, 2], "symbols": ["春", "夏"]}
        view = self.game.public(matched_probe)
        self.assertIsNone(view["last_mismatch"])
        self.assertIsNone(view["cards"][2]["symbol"])

    def test_public_corrupt_hint_never_leaks_unseen_cards(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0)  # seen 0 only
        bad_hints = [
            {"indices": [0, 1], "symbol": "春", "text": "春在 0 和 1"},
            {"indices": [1, 2], "symbol": "夏", "text": "x"},
            {"indices": [0, 0], "symbol": "春", "text": "dup"},
            {"indices": [0, 16], "symbol": "春", "text": "range"},
            {"indices": [0], "symbol": "春", "text": ""},
            {"indices": [], "symbol": "春", "text": "empty"},
            {"indices": [0, 2], "symbol": "x", "text": "mixed symbols"},
            "hint text",
        ]
        for raw in bad_hints:
            probe = copy.deepcopy(data)
            probe["hint"] = raw
            view = self.game.public(probe)
            self.assertIsNone(view["hint"], raw)
            serialized = json.dumps(view, ensure_ascii=False)
            for hidden_symbol in (DECK[2], DECK[3], DECK[4], DECK[5]):
                # None of these unseen symbols may appear via a hint (DECK[1]
                # is the same symbol as the already open card, so it may show).
                self.assertNotIn(hidden_symbol, serialized)

        # A hint referencing an already revealed card is allowed.
        probe = copy.deepcopy(data)
        probe["hint"] = {"indices": [0], "symbol": "春", "text": "第 1 行第 1 列的「春」见过"}
        view = self.game.public(probe)
        self.assertEqual(view["hint"]["indices"], [0])
        self.assertEqual(view["hint"]["symbol"], "春")

    def test_public_corrupt_scores_and_status_fall_back(self):
        data = new_deck(self.game, DECK)
        data["status"] = "weird-status"
        self.assertEqual(self.game.public(data)["status"], "playing")
        data["status"] = "user_won"
        data["scores"] = {"human": "5", "ai": None}
        data["next"] = "sideways"
        view = self.game.public(data)
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["outcome"], "user_won")
        self.assertTrue(view["finished"])
        self.assertEqual(view["scores"], {"human": 0, "ai": 0})
        self.assertEqual(view["next"], "human")

    def test_public_pvp_seat_names_fall_back_safely(self):
        for raw in (None, "bad", [], ["only-one"], ["", "  "], [1, 2], ["A", None]):
            data = new_deck(self.game, pvp=True)
            data["seat_names"] = raw
            view = self.game.public(data)
            self.assertEqual(len(view["seat_names"]), 2)
            self.assertTrue(all(isinstance(name, str) and name.strip() for name in view["seat_names"]))
            expected = ["玩家 1", "玩家 2"]
            if isinstance(raw, list):
                for index in (0, 1):
                    if index < len(raw) and isinstance(raw[index], str) and raw[index].strip():
                        expected[index] = raw[index].strip()
            self.assertEqual(view["seat_names"], expected)

        data = new_deck(self.game, pvp=True)
        data["seat_names"] = ["  长名字" + "甲" * 80, "乙"]
        view = self.game.public(data)
        self.assertEqual(len(view["seat_names"][0]), 24)
        self.assertEqual(view["seat_names"][1], "乙")

    def test_public_derives_pairs_found_from_board_when_counts_corrupt(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0)
        flip(self.game, data, 1)  # match 0-1
        data["pairs_found"] = 99
        data["matched"][4] = True  # inconsistent single matched card
        view = self.game.public(data)
        self.assertEqual(view["pairs_found"], 1)
        self.assertEqual(view["pairs_left"], 7)
        self.assertEqual(view["total_pairs"], 8)

    def test_public_never_leaks_symbols_during_a_random_game(self):
        rng = random.Random(2468)
        for seed, pvp in ((0, False), (1, True), (2, True), (3, False)):
            data = self.game.start({}, random.Random(seed))
            if pvp:
                data["pvp"] = True
                data["seat_names"] = list(NAMES)
            steps = 0
            while data["status"] == "playing" and steps < 800:
                steps += 1
                legal = legal_indices(data)
                move = rng.choice(legal)
                side_before = data["next"]
                self.game.advance(data, {"index": move}, rng)
                view = self.game.public(data)
                deck = data["cards"]
                matched = data["matched"]
                open_index = data["open"]
                mismatch = data["last_mismatch"] or {}
                mismatch_indices = mismatch.get("indices", []) if data["status"] == "playing" else []
                open_expected = data["status"] == "playing"
                for index, card in enumerate(view["cards"]):
                    if matched[index]:
                        self.assertEqual(card["state"], "matched")
                        self.assertEqual(card["symbol"], deck[index])
                    elif open_expected and index == open_index:
                        self.assertEqual(card["state"], "open")
                        self.assertEqual(card["symbol"], deck[index])
                    elif open_expected and index in mismatch_indices:
                        self.assertEqual(card["state"], "mismatch")
                        self.assertEqual(card["symbol"], deck[index])
                    else:
                        self.assertEqual(card["state"], "hidden")
                        self.assertIsNone(card["symbol"])
                expected_open = []
                if open_expected and open_index is not None:
                    expected_open.append(open_index)
                if open_expected:
                    expected_open.extend(i for i in mismatch_indices if i != open_index)
                self.assertEqual(view["open"], expected_open)
                serialized = json.dumps(view, ensure_ascii=False)
                visible_symbols = {deck[index] for index in expected_open}
                visible_symbols |= {deck[index] for index in range(TOTAL_CARDS) if matched[index]}
                for index, symbol in enumerate(deck):
                    if symbol not in visible_symbols:
                        self.assertNotIn(symbol, serialized)
                if data["status"] == "playing":
                    self.assertEqual(view["next"], data["next"])
                    self.assertEqual(view["outcome"], "")
                del side_before


class SoloRuleTests(unittest.TestCase):
    def setUp(self):
        self.game = MemoryDuelGame()
        self.rng = random.Random(1)

    def test_start_state_shape(self):
        data = self.game.start({}, self.rng)
        self.assertEqual(set(data), SOLO_RESTART_KEYS)
        self.assertEqual(len(data["cards"]), TOTAL_CARDS)
        self.assertEqual(sorted(data["cards"].count(symbol) for symbol in SYMBOLS), [2] * TOTAL_PAIRS)
        self.assertEqual(set(data["cards"]), set(SYMBOLS))
        self.assertEqual(data["matched"], [False] * TOTAL_CARDS)
        self.assertEqual(data["seen"], [False] * TOTAL_CARDS)
        self.assertIsNone(data["open"])
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["status"], "playing")
        self.assertEqual((data["moves"], data["flips"], data["pairs_found"]), (0, 0, 0))
        self.assertIsNone(data["last_mismatch"])
        self.assertIsNone(data["hint"])
        self.assertEqual(data["hint_count"], 0)
        self.assertEqual(data["event_seq"], 0)
        self.assertEqual(data["last_event"], {"seq": 0, "type": "start"})
        self.assertNotIn("pvp", data)
        self.assertNotIn("seat_names", data)

    def test_start_shuffles_the_standard_deck_through_rng(self):
        probe = ShuffleProbe(seed=5)
        data = self.game.start({}, probe)
        self.assertEqual(len(probe.seen), 1)
        self.assertEqual(sorted(probe.seen[0]), sorted([symbol for symbol in SYMBOLS for _ in range(2)]))
        expected = list(probe.seen[0])
        random.Random(5).shuffle(expected)
        self.assertEqual(data["cards"], expected)

    def test_start_respects_rng_seed(self):
        first = self.game.start({}, random.Random(1234))["cards"]
        again = self.game.start({}, random.Random(1234))["cards"]
        other = self.game.start({}, random.Random(4321))["cards"]
        self.assertEqual(first, again)
        self.assertNotEqual(first, other)

    def test_first_flip_opens_card_and_keeps_the_turn(self):
        data = new_deck(self.game, DECK)
        turn = flip(self.game, data, 3, self.rng)
        self.assertFalse(turn.finished)
        self.assertIn("夏", turn.facts)
        self.assertIn("第 1 行第 4 列", turn.facts)
        self.assertEqual(data["open"], 3)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["flips"], 1)
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})
        self.assertEqual(data["matched"], [False] * TOTAL_CARDS)
        self.assertTrue(data["seen"][3])
        self.assertEqual(data["last_event"]["type"], "first_flip")
        self.assertEqual(data["last_event"]["indices"], [3])
        self.assertEqual(data["last_event"]["symbol"], "夏")
        self.assertEqual(data["last_event"]["actor"], "human")
        self.assertEqual(data["event_seq"], 1)
        self.assertIsNone(data["last_mismatch"])
        self.assertIsNone(data["hint"])

    def test_match_scores_and_keeps_the_same_side(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0, self.rng)
        turn = flip(self.game, data, 1, self.rng)
        self.assertFalse(turn.finished)
        self.assertIn("配对成功", turn.facts)
        self.assertIn("你得 1 分", turn.facts)
        self.assertEqual(data["scores"], {"human": 1, "ai": 0})
        self.assertEqual((data["pairs_found"], data["moves"], data["flips"]), (1, 1, 2))
        self.assertEqual((data["matched"][0], data["matched"][1]), (True, True))
        self.assertIsNone(data["open"])
        self.assertEqual(data["next"], "human")
        self.assertIsNone(data["last_mismatch"])
        self.assertEqual(data["last_event"]["type"], "match")
        self.assertEqual(data["last_event"]["indices"], [0, 1])
        self.assertEqual(data["last_event"]["actor"], "human")
        self.assertIsNone(self.game.ai_delay(data))

    def test_successful_pairs_keep_the_turn_for_another_pair(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 1, self.rng)
        self.assertEqual(data["next"], "human")
        self.assertIsNone(self.game.ai_delay(data))
        flip(self.game, data, 2, self.rng)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["open"], 2)
        turn = flip(self.game, data, 3, self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["scores"], {"human": 2, "ai": 0})
        self.assertEqual(data["pairs_found"], 2)
        self.assertEqual(data["next"], "human")
        self.assertIsNone(self.game.ai_delay(data))

    def test_mismatch_hands_the_turn_to_the_ai(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0, self.rng)
        turn = flip(self.game, data, 2, self.rng)
        self.assertFalse(turn.finished)
        self.assertIn("不是一对", turn.facts)
        self.assertIn("轮到伙伴翻牌", turn.facts)
        self.assertEqual(data["next"], "ai")
        self.assertIsNone(data["open"])
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})
        self.assertEqual(data["matched"], [False] * TOTAL_CARDS)
        self.assertEqual((data["pairs_found"], data["moves"], data["flips"]), (0, 1, 2))
        mismatch = data["last_mismatch"]
        self.assertEqual(mismatch["indices"], [0, 2])
        self.assertEqual(mismatch["symbols"], ["春", "夏"])
        self.assertEqual(mismatch["actor"], "human")
        self.assertEqual(data["last_event"]["type"], "mismatch")
        self.assertEqual(data["last_event"]["indices"], [0, 2])
        self.assertEqual(data["last_event"]["symbols"], ["春", "夏"])
        self.assertEqual(self.game.ai_delay(data), AI_DELAY)

    def test_repeat_open_card_is_rejected_without_change(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0, self.rng)
        before = copy.deepcopy(data)
        turn = flip(self.game, data, 0, self.rng)
        self.assertFalse(turn.finished)
        self.assertIn("已经翻开", turn.facts)
        self.assertEqual(data, before)

    def test_matched_card_is_rejected_without_change(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 1, self.rng)
        before = copy.deepcopy(data)
        for payload in ({"index": 0}, {"index": 1}, 0, 1):
            turn = self.game.advance(data, payload, self.rng)
            self.assertFalse(turn.finished)
            self.assertIn("已经配对", turn.facts)
            self.assertEqual(data, before)

    def test_advance_is_rejected_while_the_ai_is_to_move(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 2, self.rng)
        self.assertEqual(data["next"], "ai")
        before = copy.deepcopy(data)
        for payload in ({"index": 1}, {"index": 3}, {"index": 0}):
            turn = flip(self.game, data, payload, self.rng)
            self.assertFalse(turn.finished)
            self.assertEqual(data, before)
        self.assertIn("伙伴", turn.facts)

    def test_first_flip_clears_previous_hint_and_mismatch(self):
        data = new_deck(self.game, DECK_TRAP)
        data["seen"][0] = data["seen"][2] = True
        self.game.hint(data)
        self.assertIsNotNone(data["hint"])
        flip(self.game, data, 4, self.rng)
        self.assertIsNone(data["hint"])
        self.assertIsNone(self.game.public(data)["hint"])

        # A mismatch stays public through the AI turn until the next flip clears it.
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 2, self.rng)
        self.assertIsNotNone(data["last_mismatch"])
        self.assertIsNotNone(self.game.public(data)["last_mismatch"])
        # AI flips first (clears mismatch); then hand the turn back with a miss.
        # Force the AI to miss: pick 4 (秋) then an unknown 春 card (index 1).
        asyncio.run(self.game.ai_turn(data, SeqRng([2, 0]), no_speak))
        self.assertIsNone(data["last_mismatch"])
        self.assertIsNone(self.game.public(data)["last_mismatch"])
        self.assertIsNotNone(data["open"])
        asyncio.run(self.game.ai_turn(data, FirstChoiceRng(), no_speak))
        self.assertEqual(data["next"], "human")

    def test_moves_and_flips_only_count_accepted_cards(self):
        data = new_deck(self.game, DECK)
        before = copy.deepcopy(data)
        flip(self.game, data, {"index": 16}, self.rng)
        flip(self.game, data, "nonsense", self.rng)
        self.assertEqual(data, before)
        flip(self.game, data, 0, self.rng)
        self.assertEqual((data["moves"], data["flips"]), (0, 1))
        flip(self.game, data, 0, self.rng)  # repeat open
        self.assertEqual((data["moves"], data["flips"]), (0, 1))
        flip(self.game, data, 2, self.rng)
        self.assertEqual((data["moves"], data["flips"]), (1, 2))
        self.assertEqual(data["last_event"]["type"], "mismatch")

    def test_human_sweep_wins_the_solo_game(self):
        data = new_deck(self.game, DECK)
        last = None
        for pair in range(TOTAL_PAIRS):
            first, second = pair * 2, pair * 2 + 1
            if pair:
                self.assertIsNone(self.game.ai_delay(data))
                self.assertEqual(data["next"], "human")
            flip(self.game, data, first, self.rng)
            self.assertEqual(data["next"], "human")
            last = flip(self.game, data, second, self.rng)
        self.assertTrue(last.finished)
        self.assertEqual(last.outcome, "user_won")
        self.assertIn("你赢了这局", last.facts)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["scores"], {"human": 8, "ai": 0})
        self.assertEqual((data["pairs_found"], data["moves"], data["flips"]), (8, 8, 16))
        self.assertEqual(data["matched"], [True] * TOTAL_CARDS)
        self.assertIsNone(self.game.ai_delay(data))
        view = self.game.public(data)
        self.assertTrue(view["finished"])
        self.assertEqual(view["outcome"], "user_won")
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["pairs_left"], 0)
        self.assertEqual(view["last_event"]["type"], "win")
        self.assertEqual(view["last_event"]["outcome"], "user_won")
        self.assertIsNone(view["open_index"])

    def test_ai_sweep_wins_the_solo_game(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 2, self.rng)  # human mismatch -> AI turn
        turns = drain_ai(self.game, data, FirstChoiceRng())
        self.assertTrue(turns)
        self.assertTrue(turns[-1].finished)
        self.assertEqual(turns[-1].outcome, "bot_won")
        self.assertIn("伙伴赢下了这局", turns[-1].facts)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["scores"], {"human": 0, "ai": 8})
        self.assertEqual(data["matched"], [True] * TOTAL_CARDS)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(self.game.public(data)["outcome"], "bot_won")

    def test_human_can_finish_last_pair_but_still_lose(self):
        data = near_end(self.game, human=2, ai=5, next_side="human")
        flip(self.game, data, 14, self.rng)
        self.assertEqual(data["next"], "human")
        last = flip(self.game, data, 15, self.rng)
        self.assertTrue(last.finished)
        self.assertEqual(last.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["scores"], {"human": 3, "ai": 5})
        self.assertEqual(data["next"], "ai")
        self.assertIn("伙伴赢下了这局", last.facts)

    def test_ai_can_finish_last_pair_but_still_lose(self):
        data = near_end(self.game, human=5, ai=2, next_side="ai")
        turns = drain_ai(self.game, data, FirstChoiceRng())
        self.assertTrue(turns[-1].finished)
        self.assertEqual(turns[-1].outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["scores"], {"human": 5, "ai": 3})
        self.assertEqual(data["next"], "human")
        self.assertIn("你赢了这局", turns[-1].facts)

    def test_draw_when_human_finishes_with_tied_scores(self):
        data = near_end(self.game, human=3, ai=4, next_side="human")
        flip(self.game, data, 14, self.rng)
        last = flip(self.game, data, 15, self.rng)
        self.assertTrue(last.finished)
        self.assertEqual(last.outcome, "draw")
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["scores"], {"human": 4, "ai": 4})
        self.assertEqual(data["next"], "human")
        self.assertIn("双方打成平手", last.facts)

    def test_draw_when_ai_finishes_with_tied_scores(self):
        data = near_end(self.game, human=4, ai=3, next_side="ai")
        turns = drain_ai(self.game, data, FirstChoiceRng())
        self.assertTrue(turns[-1].finished)
        self.assertEqual(turns[-1].outcome, "draw")
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["scores"], {"human": 4, "ai": 4})
        self.assertEqual(data["next"], "human")
        self.assertIn("双方打成平手", turns[-1].facts)

    def test_advance_after_finish_is_inert_for_every_outcome(self):
        for human, ai, next_side in ((2, 5, "human"), (5, 2, "ai"), (3, 4, "human")):
            data = near_end(self.game, human=human, ai=ai, next_side=next_side)
            if next_side == "human":
                flip(self.game, data, 14, self.rng)
                flip(self.game, data, 15, self.rng)
            else:
                drain_ai(self.game, data, FirstChoiceRng())
            self.assertNotEqual(data["status"], "playing")
            before = copy.deepcopy(data)
            for payload in ({"index": 0}, {"index": 14}, {"index": 15}, "bad"):
                turn = flip(self.game, data, payload, self.rng)
                self.assertFalse(turn.finished)
                self.assertTrue(turn.facts)
                self.assertEqual(data, before)

    def test_solo_concede_sets_stopped_and_keeps_scores(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 1, self.rng)  # 1-0
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertIn("你配对了 1 对", turn.facts)
        self.assertIn("伙伴配对了 0 对", turn.facts)
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["scores"], {"human": 1, "ai": 0})
        self.assertEqual(data["last_event"]["type"], "concede")
        self.assertEqual(data["last_event"]["outcome"], "stopped")
        self.assertIsNone(data["hint"])
        self.assertIsNone(self.game.ai_delay(data))
        view = self.game.public(data)
        self.assertTrue(view["finished"])
        self.assertEqual(view["outcome"], "stopped")
        self.assertFalse(view["next"] == "ai")

    def test_solo_concede_still_stops_when_ai_is_to_move(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 2, self.rng)
        self.assertEqual(data["next"], "ai")
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["next"], "human")
        self.assertIsNone(self.game.ai_delay(data))
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})

    def test_solo_concede_does_not_overwrite_a_finished_game(self):
        for human, ai, next_side, expected in ((2, 5, "human", "bot_won"), (5, 2, "ai", "user_won"),
                                               (3, 4, "human", "draw")):
            data = near_end(self.game, human=human, ai=ai, next_side=next_side)
            if next_side == "human":
                flip(self.game, data, 14, self.rng)
                flip(self.game, data, 15, self.rng)
            else:
                drain_ai(self.game, data, FirstChoiceRng())
            self.assertEqual(data["status"], expected)
            before = copy.deepcopy(data)
            turn = self.game.concede(data)
            self.assertEqual(data, before)
            self.assertFalse(turn.finished)
            self.assertEqual(turn.outcome, "")
            self.assertIn("结束", turn.facts)

        data = new_deck(self.game, DECK)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 2, self.rng)
        self.assertIsNotNone(self.game.concede(data).outcome)
        before = copy.deepcopy(data)
        self.game.concede(data)
        self.assertEqual(data, before)


class SoloHintTests(unittest.TestCase):
    def setUp(self):
        self.game = MemoryDuelGame()

    def test_hint_without_any_known_card_is_friendly_and_read_only(self):
        data = new_deck(self.game, DECK)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertTrue(turn.generated)
        self.assertIn("提示", turn.facts)
        self.assertEqual(data, before)
        self.assertIsNone(self.game.public(data)["hint"])

    def test_hint_prefers_a_known_pair_and_stays_on_public_information(self):
        data = new_deck(self.game, DECK_TRAP)
        data["seen"][0] = data["seen"][2] = True  # 春 at 0 and 2 were shown earlier
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        hint = data["hint"]
        self.assertEqual(hint["indices"], [0, 2])
        self.assertEqual(hint["symbol"], "春")
        self.assertIn("第 1 行第 1 列", turn.facts)
        self.assertIn("第 1 行第 3 列", turn.facts)
        self.assertIn("春", turn.facts)
        self.assertEqual(data["hint_count"], 1)
        view = self.game.public(data)
        self.assertEqual(view["hint"]["indices"], [0, 2])
        self.assertNotIn("夏", turn.facts)
        # Only the hint bookkeeping changed; the board is untouched.
        for key in ("hint", "hint_count"):
            data[key] = before[key]
        self.assertEqual(data, before)

    def test_hint_cycles_between_known_pairs(self):
        data = new_deck(self.game, DECK_TRAP)
        for index in (0, 2, 1, 3):
            data["seen"][index] = True
        self.game.hint(data)
        first = list(data["hint"]["indices"])
        self.game.hint(data)
        second = list(data["hint"]["indices"])
        self.assertNotEqual(first, second)
        self.assertEqual({tuple(first), tuple(second)}, {(0, 2), (1, 3)})
        self.assertEqual(data["hint_count"], 2)

    def test_hint_with_open_card_and_known_mate(self):
        data = new_deck(self.game, DECK_TRAP)
        flip(self.game, data, 0)  # 春 opens
        data["seen"][2] = True    # its mate was seen earlier
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data["hint"]["indices"], [0, 2])
        self.assertIn("刚翻开的第 1 行第 1 列", turn.facts)
        self.assertIn("第 1 行第 3 列", turn.facts)
        self.assertEqual(data["hint"]["symbol"], "春")
        updated = copy.deepcopy(data)
        for key in ("hint", "hint_count"):
            updated[key] = before[key]
        self.assertEqual(updated, before)
        self.assertNotIn("夏", turn.facts)

    def test_hint_with_open_card_and_unknown_mate_does_not_name_another_symbol(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0)  # 春 opens; its mate (1) is unseen
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data["hint"]["indices"], [0])
        self.assertIn("另一张还没露过面", turn.facts)
        self.assertIn("春", turn.facts)
        for symbol in SYMBOLS:
            if symbol != "春":
                self.assertNotIn(symbol, turn.facts)
        for key in ("hint", "hint_count"):
            data[key] = before[key]
        self.assertEqual(data, before)

    def test_hint_with_one_known_single_card_reminds_without_revealing_more(self):
        data = new_deck(self.game, DECK_TRAP)
        data["seen"][4] = True  # 秋 at 4 has only been seen once
        turn = self.game.hint(data)
        self.assertEqual(data["hint"]["indices"], [4])
        self.assertIn("第 2 行第 1 列", turn.facts)
        self.assertIn("秋", turn.facts)
        self.assertIn("搭档还没露过面", turn.facts)
        for symbol in SYMBOLS:
            if symbol != "秋":
                self.assertNotIn(symbol, turn.facts)

    def test_hint_clears_after_the_next_flip(self):
        data = new_deck(self.game, DECK_TRAP)
        data["seen"][0] = data["seen"][2] = True
        self.game.hint(data)
        self.assertEqual(self.game.public(data)["hint"]["indices"], [0, 2])
        flip(self.game, data, 0)
        self.assertIsNone(data["hint"])
        self.assertIsNone(self.game.public(data)["hint"])

    def test_hint_on_finished_game_is_inert(self):
        data = near_end(self.game, human=5, ai=2, next_side="ai")
        drain_ai(self.game, data, FirstChoiceRng())
        self.assertEqual(data["status"], "user_won")
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertTrue(turn.generated)
        self.assertEqual(data, before)

    def test_solo_hints_only_reference_public_information(self):
        for seed in range(6):
            rng = random.Random(seed)
            picker = random.Random(seed + 100)
            data = self.game.start({}, rng)
            steps = 0
            while data["status"] == "playing" and steps < 300:
                steps += 1
                before = copy.deepcopy(data)
                turn = self.game.hint(data)
                self.assertTrue(turn.generated)
                hint = data["hint"]
                seen = data["seen"]
                cards = data["cards"]
                if hint is not None:
                    for index in hint["indices"]:
                        self.assertTrue(seen[index] or data["matched"][index] or data["open"] == index)
                    mentioned = {symbol for symbol in SYMBOLS if symbol in turn.facts}
                    known_symbols = {cards[i] for i in range(TOTAL_CARDS) if seen[i]}
                    self.assertTrue(mentioned <= known_symbols, (mentioned, known_symbols))
                    for index in positions_in(turn.facts):
                        self.assertTrue(seen[index] or data["matched"][index] or data["open"] == index)
                    for key in ("hint", "hint_count"):
                        data[key] = before[key]
                    self.assertEqual(data, before, "hint must not change the board")
                else:
                    self.assertEqual(data, before)
                if data["next"] == "human":
                    legal = legal_indices(data)
                    flip(self.game, data, picker.choice(legal), rng)
                else:
                    asyncio.run(self.game.ai_turn(data, picker, no_speak))
            self.assertNotEqual(data["status"], "playing", seed)


class SoloAiTests(unittest.TestCase):
    def setUp(self):
        self.game = MemoryDuelGame()

    def test_ai_delay_only_runs_for_the_solo_ai_turn(self):
        data = new_deck(self.game, DECK)
        self.assertIsNone(self.game.ai_delay(data))
        flip(self.game, data, 0)
        self.assertIsNone(self.game.ai_delay(data))
        flip(self.game, data, 2)  # mismatch -> ai
        self.assertEqual(self.game.ai_delay(data), AI_DELAY)
        self.assertGreater(self.game.ai_delay(data), 0)
        # PvP never has an AI delay, even when it is the ai side's turn.
        pvp = new_deck(self.game, DECK, pvp=True)
        flip(self.game, pvp, 0)
        flip(self.game, pvp, 2)
        self.assertEqual(pvp["next"], "ai")
        self.assertIsNone(self.game.ai_delay(pvp))
        finished = near_end(self.game, human=5, ai=2, next_side="ai")
        drain_ai(self.game, finished, FirstChoiceRng())
        self.assertIsNone(self.game.ai_delay(finished))
        self.assertIsNone(self.game.ai_delay(None))

    def test_ai_turn_does_nothing_when_it_is_the_humans_turn(self):
        data = new_deck(self.game, DECK)
        before = copy.deepcopy(data)
        turn = asyncio.run(self.game.ai_turn(data, FirstChoiceRng(), no_speak))
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertIn("轮到你了", turn.facts)

    def test_ai_turn_is_harmless_in_pvp_even_mid_pair(self):
        data = new_deck(self.game, DECK_TRAP, pvp=True)
        flip(self.game, data, 0)
        flip(self.game, data, 1)  # mismatch -> seat 1 to move; open is None
        before = copy.deepcopy(data)
        turn = asyncio.run(self.game.ai_turn(data, FirstChoiceRng(), no_speak))
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})
        self.assertIn("双人", turn.facts)
        # ... and when seat 1 has a first card open.
        flip(self.game, data, 2)
        before = copy.deepcopy(data)
        turn = asyncio.run(self.game.ai_turn(data, FirstChoiceRng(), no_speak))
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)

    def test_ai_turn_is_inert_on_a_finished_game(self):
        data = near_end(self.game, human=5, ai=2, next_side="ai")
        drain_ai(self.game, data, FirstChoiceRng())
        before = copy.deepcopy(data)
        turn = asyncio.run(self.game.ai_turn(data, FirstChoiceRng(), no_speak))
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)

    def test_ai_flips_exactly_one_card_per_call_and_schedules_the_next(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0)
        flip(self.game, data, 2)  # mismatch -> AI turn, no open card
        rng = FirstChoiceRng()
        turn = asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(data["flips"], 3)
        self.assertEqual(data["moves"], 1)
        self.assertIsNotNone(data["open"])
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})
        self.assertEqual(self.game.ai_delay(data), AI_DELAY)
        self.assertEqual(rng.pools, [14])  # 14 unseen cards were in the random pool
        self.assertTrue(data["seen"][data["open"]])

    def test_ai_known_pair_is_taken_first(self):
        data = new_deck(self.game, DECK_TRAP, seed=2)
        data["next"] = "ai"
        data["seen"][0] = data["seen"][2] = True  # complete known pair 春 at 0/2
        rng = FirstChoiceRng()
        first = asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertIn("春", first.facts)
        self.assertEqual(data["open"], 0)
        self.assertEqual(data["next"], "ai")
        second = asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertIn("配对成功", second.facts)
        self.assertEqual((data["matched"][0], data["matched"][2]), (True, True))
        self.assertEqual(data["scores"], {"human": 0, "ai": 1})
        self.assertEqual(data["next"], "ai")
        self.assertIsNone(data["last_mismatch"])
        self.assertEqual(data["last_event"]["indices"], [0, 2])
        self.assertEqual(rng.pools, [])  # no random guess was needed at all

    def test_ai_uses_second_flip_known_mate(self):
        data = new_deck(self.game, DECK_TRAP, seed=2)
        data["next"] = "ai"
        data["seen"][0] = True  # 春 at 0 remembered; 2 not seen yet
        rng = FirstChoiceRng()
        asyncio.run(self.game.ai_turn(data, rng, no_speak))
        # No complete pair known yet: it opens the smallest unseen card (1 = 夏).
        self.assertEqual(data["open"], 1)
        self.assertEqual(rng.pools, [15])
        # Now make a fresh state with the first card's mate known: open 0, 春's mate 2 seen.
        data = new_deck(self.game, DECK_TRAP, seed=2)
        data["next"] = "ai"
        data["open"] = 0
        data["seen"][0] = data["seen"][2] = True
        rng = FirstChoiceRng()
        turn = asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertIn("配对成功", turn.facts)
        self.assertEqual(data["last_event"]["indices"], [0, 2])
        self.assertEqual(data["scores"], {"human": 0, "ai": 1})
        self.assertEqual(rng.pools, [])

    def test_ai_never_peeks_at_unseen_cards_when_guessing_the_second(self):
        # 春 at 0 and 2, 夏 at 1 and 3, ... — the mate of the first pick (0) is
        # at index 2.  A peeking AI would flip 2 and score; an honest AI picks
        # the first unseen card in its random pool (index 1) and mismatches.
        data = new_deck(self.game, DECK_TRAP)
        data["next"] = "ai"
        rng = FirstChoiceRng()
        first = asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertEqual(data["open"], 0)
        self.assertIn("春", first.facts)
        second = asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertIn("不是一对", second.facts)
        self.assertEqual(data["last_event"]["indices"], [0, 1])
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})
        self.assertEqual(data["next"], "human")
        self.assertFalse(data["matched"][2])
        self.assertIsNone(self.game.ai_delay(data))
        self.assertIsNotNone(self.game.public(data)["last_mismatch"])

    def test_ai_unknown_picks_follow_the_supplied_rng(self):
        data = new_deck(self.game, DECK)
        data["next"] = "ai"
        rng = SeqRng([7, 3])
        asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertEqual(data["open"], 7)       # 冬
        asyncio.run(self.game.ai_turn(data, rng, no_speak))
        # candidates exclude 7: [0,1,2,3,4,5,6,8,...]; position 3 -> index 3 (夏)
        self.assertEqual(data["last_event"]["indices"], [7, 3])
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})
        self.assertEqual(data["next"], "human")
        self.assertEqual(rng.pools, [(16, 7), (15, 3)])

    def test_ai_remembers_cards_revealed_by_the_human(self):
        data = new_deck(self.game, DECK_TRAP)
        flip(self.game, data, 0)  # human opens 春 at 0
        flip(self.game, data, 1)  # human misses with 夏 at 1; seen 0 and 1
        self.assertEqual(data["next"], "ai")
        rng = FirstChoiceRng()
        asyncio.run(self.game.ai_turn(data, rng, no_speak))  # first pick 2 (春)
        self.assertEqual(data["open"], 2)
        turn = asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertIn("配对成功", turn.facts)
        self.assertEqual(data["last_event"]["indices"], [2, 0])
        self.assertEqual((data["matched"][0], data["matched"][2]), (True, True))
        self.assertEqual(data["scores"], {"human": 0, "ai": 1})
        self.assertEqual(data["next"], "ai")

    def test_ai_does_not_use_peeking_after_its_own_first_flip(self):
        # Open 5 (冬, unseen card); its mate is at 7.  AI's second pick must come
        # from the unseen pool by rng, not from hidden symbols: FirstChoice picks
        # the smallest unseen index 0 (春), so the attempt misses.
        data = new_deck(self.game, DECK_TRAP)
        data["next"] = "ai"
        data["open"] = 5
        data["seen"][5] = True
        rng = FirstChoiceRng()
        turn = asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertIn("不是一对", turn.facts)
        self.assertEqual(data["last_event"]["indices"], [5, 0])
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})
        self.assertEqual(data["next"], "human")

    def test_ai_recovers_from_a_corrupt_open_index(self):
        data = new_deck(self.game, DECK)
        data["next"] = "ai"
        data["open"] = 99
        rng = FirstChoiceRng()
        turn = asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertTrue(turn.facts)
        self.assertEqual(data["flips"], 1)
        self.assertIn(data["open"], range(TOTAL_CARDS))

    def test_ai_accesses_only_seen_symbols(self):
        """Instrument the deck so reading an unseen symbol fails the test."""
        data = new_deck(self.game, DECK_TRAP)
        data["next"] = "ai"
        cards = data["cards"]
        seen = data["seen"]

        class GuardedDeck(list):
            def __getitem__(self, index):
                if isinstance(index, int) and not seen[index]:
                    raise AssertionError(f"AI peeked at hidden card {index}")
                return list.__getitem__(self, index)

        data["cards"] = GuardedDeck(cards)
        rng = FirstChoiceRng()
        asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertEqual(data["open"], 0)
        asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertEqual(data["last_event"]["type"], "mismatch")
        self.assertEqual(data["last_event"]["indices"], [0, 1])

    def test_random_solo_games_finish_with_consistent_outcomes(self):
        self.game = MemoryDuelGame()

        async def autoplay(seed):
            rng = random.Random(seed)
            picker = random.Random(seed + 1000)
            data = self.game.start({}, rng)
            steps = 0
            while data["status"] == "playing" and steps < 800:
                steps += 1
                if data["next"] == "human":
                    self.assertIsNone(self.game.ai_delay(data))
                    legal = legal_indices(data)
                    turn = self.game.advance(data, {"index": picker.choice(legal)}, rng)
                    self.assertEqual(bool(turn.finished), data["status"] != "playing")
                else:
                    self.assertIsNotNone(self.game.ai_delay(data))
                    before = data["flips"]
                    turn = await self.game.ai_turn(data, picker, no_speak)
                    self.assertEqual(data["flips"], before + 1)
                    self.assertEqual(bool(turn.finished), data["status"] != "playing")
            return data, steps

        for seed in range(10):
            data, steps = asyncio.run(autoplay(seed))
            self.assertLess(steps, 800, seed)
            self.assertIn(data["status"], ("user_won", "bot_won", "draw"), seed)
            self.assertEqual(sum(1 for value in data["matched"] if value), TOTAL_CARDS, seed)
            self.assertEqual(sum(data["scores"].values()), TOTAL_PAIRS, seed)
            self.assertEqual(data["pairs_found"], TOTAL_PAIRS, seed)
            human, ai = data["scores"]["human"], data["scores"]["ai"]
            expected = "user_won" if human > ai else "bot_won" if ai > human else "draw"
            self.assertEqual(data["status"], expected, seed)
            self.assertEqual(self.game.public(data)["outcome"], expected, seed)
            self.assertIsNone(self.game.ai_delay(data), seed)

    def test_random_solo_game_with_a_memory_human_is_competitive(self):
        """A human using revealed-card memory must actually be able to win."""
        rng = random.Random(17)
        data = self.game.start({}, rng)
        steps = 0
        while data["status"] == "playing" and steps < 600:
            steps += 1
            if data["next"] == "human":
                # Pick a fully known pair if there is one; otherwise an unseen card.
                cards, matched, seen = data["cards"], data["matched"], data["seen"]
                unmatched = [i for i in range(TOTAL_CARDS) if not matched[i]]
                if data["open"] is None:
                    known = {}
                    for index in unmatched:
                        if seen[index]:
                            known.setdefault(cards[index], []).append(index)
                    pair = next((found for found in known.values() if len(found) >= 2), None)
                    if pair is not None:
                        move = pair[0]
                    else:
                        unseen = [i for i in unmatched if not seen[i]] or unmatched
                        move = rng.choice(unseen)
                else:
                    symbol = cards[data["open"]]
                    mates = [i for i in unmatched if i != data["open"] and seen[i] and cards[i] == symbol]
                    if mates:
                        move = mates[0]
                    else:
                        unseen = [i for i in unmatched if i != data["open"] and not seen[i]]
                        move = rng.choice(unseen or [i for i in unmatched if i != data["open"]])
                self.game.advance(data, {"index": move}, rng)
            else:
                asyncio.run(self.game.ai_turn(data, rng, no_speak))
        self.assertNotEqual(data["status"], "playing")
        self.assertEqual(sum(data["scores"].values()), TOTAL_PAIRS)
        self.assertGreaterEqual(data["scores"]["human"], 1)



class PvpRuleTests(unittest.TestCase):
    """Seat 0 is ``human`` (first mover), seat 1 is ``ai`` (second mover)."""

    def setUp(self):
        self.game = MemoryDuelGame()
        self.rng = random.Random(1)

    def test_pvp_first_flips_and_mismatches_toggle_both_directions(self):
        data = new_deck(self.game, DECK_TRAP, pvp=True)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["seat_names"], list(NAMES))

        turn = flip(self.game, data, 0, self.rng)
        self.assertIn("阿黑翻开了第 1 行第 1 列的「春」", turn.facts)
        self.assertEqual(data["open"], 0)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["last_event"]["actor"], "human")

        turn = flip(self.game, data, 1, self.rng)  # 春 vs 夏 -> seat 1 to move
        self.assertIn("不是一对", turn.facts)
        self.assertIn("轮到小白翻牌", turn.facts)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["last_event"]["actor"], "human")
        self.assertEqual(data["last_mismatch"]["indices"], [0, 1])
        self.assertIsNone(data["open"])

        turn = flip(self.game, data, 2, self.rng)  # seat 1 opens 春
        self.assertIn("小白翻开了第 1 行第 3 列的「春」", turn.facts)
        self.assertEqual(data["open"], 2)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["last_event"]["actor"], "ai")
        self.assertIsNone(data["last_mismatch"])

        turn = flip(self.game, data, 3, self.rng)  # 春 vs 夏 -> back to seat 0
        self.assertIn("轮到阿黑翻牌", turn.facts)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["last_event"]["actor"], "ai")
        self.assertEqual(data["last_mismatch"]["indices"], [2, 3])
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})
        for forbidden in ("伙伴", "你", "我"):
            self.assertNotIn(forbidden, turn.facts)

    def test_pvp_matches_score_for_both_seats_and_keep_the_turn(self):
        data = new_deck(self.game, DECK, pvp=True)
        # Seat 0 matches two pairs in a row.
        flip(self.game, data, 0, self.rng)
        turn = flip(self.game, data, 1, self.rng)
        self.assertIn("阿黑配对成功", turn.facts)
        self.assertIn("阿黑再得 1 分", turn.facts)
        self.assertEqual(data["scores"], {"human": 1, "ai": 0})
        self.assertEqual(data["next"], "human")
        flip(self.game, data, 2, self.rng)
        flip(self.game, data, 3, self.rng)
        self.assertEqual(data["scores"], {"human": 2, "ai": 0})
        self.assertEqual(data["next"], "human")
        view = self.game.public(data)
        self.assertEqual(view["scores"], {"human": 2, "ai": 0})
        self.assertEqual(view["seat_scores"], [2, 0])
        self.assertEqual(view["pairs_found"], 2)

        # Seat 0 misses (4 秋 vs 6 冬); seat 1 now gets the turn and scores twice.
        flip(self.game, data, 4, self.rng)
        turn = flip(self.game, data, 6, self.rng)
        self.assertEqual(data["next"], "ai")
        self.assertIn("轮到小白翻牌", turn.facts)
        flip(self.game, data, 5, self.rng)  # seat 1 opens 秋 (known mate at 4)
        turn = flip(self.game, data, 4, self.rng)  # match 4-5 for seat 1
        self.assertIn("小白配对成功", turn.facts)
        self.assertIn("小白再得 1 分", turn.facts)
        self.assertEqual(data["scores"], {"human": 2, "ai": 1})
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["last_event"]["actor"], "ai")
        flip(self.game, data, 6, self.rng)
        flip(self.game, data, 7, self.rng)  # match 6-7 for seat 1
        self.assertEqual(data["scores"], {"human": 2, "ai": 2})
        self.assertEqual(data["next"], "ai")
        view = self.game.public(data)
        self.assertEqual(view["scores"], {"human": 2, "ai": 2})
        self.assertEqual(view["seat_scores"], [2, 2])
        self.assertEqual(view["pairs_found"], 4)
        self.assertEqual(view["open"], [])
        self.assertIsNone(view["open_index"])

    def test_pvp_bad_payloads_do_not_change_state_for_either_side(self):
        # Seat 0 to move.
        data = new_deck(self.game, DECK_TRAP, pvp=True)
        for payload in BAD_MOVES:
            before = copy.deepcopy(data)
            turn = self.game.advance(data, payload, self.rng)
            self.assertFalse(turn.finished)
            self.assertEqual(data, before, repr(payload)[:80])
        # Seat 1 to move.
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 1, self.rng)
        self.assertEqual(data["next"], "ai")
        for payload in BAD_MOVES:
            before = copy.deepcopy(data)
            turn = self.game.advance(data, payload, self.rng)
            self.assertFalse(turn.finished)
            self.assertEqual(data, before, repr(payload)[:80])
        # Seat 1 with a first card already open.
        flip(self.game, data, 2, self.rng)
        for payload in BAD_MOVES:
            before = copy.deepcopy(data)
            self.game.advance(data, payload, self.rng)
            self.assertEqual(data, before, repr(payload)[:80])

    def test_pvp_illegal_open_and_matched_cards_are_rejected_for_each_side(self):
        data = new_deck(self.game, DECK, pvp=True)
        flip(self.game, data, 0, self.rng)
        before = copy.deepcopy(data)
        turn = flip(self.game, data, 0, self.rng)
        self.assertIn("已经翻开", turn.facts)
        self.assertEqual(data, before)
        flip(self.game, data, 1, self.rng)  # seat 0 matches 0-1
        before = copy.deepcopy(data)
        for index in (0, 1):
            turn = flip(self.game, data, index, self.rng)
            self.assertIn("已经配对", turn.facts)
            self.assertEqual(data, before)

        flip(self.game, data, 2, self.rng)  # 夏
        flip(self.game, data, 4, self.rng)  # 秋 -> mismatch, seat 1
        self.assertEqual(data["next"], "ai")
        flip(self.game, data, 2, self.rng)  # seat 1 re-opens 夏 at 2
        before = copy.deepcopy(data)
        turn = flip(self.game, data, 2, self.rng)
        self.assertIn("已经翻开", turn.facts)
        self.assertEqual(data, before)
        flip(self.game, data, 3, self.rng)  # 夏 at 3 -> match for seat 1
        self.assertEqual(data["scores"], {"human": 1, "ai": 1})
        before = copy.deepcopy(data)
        for index in (2, 3):
            turn = flip(self.game, data, index, self.rng)
            self.assertIn("已经配对", turn.facts)
            self.assertEqual(data, before)

    def test_pvp_concede_by_seat0_gives_the_win_to_seat1(self):
        data = new_deck(self.game, DECK_TRAP, pvp=True)
        self.assertEqual(data["next"], "human")
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("阿黑 认输了", turn.facts)
        self.assertIn("小白 拿下", turn.facts)
        self.assertIn("最终比分：阿黑 0 : 0 小白", turn.facts)
        for forbidden in ("伙伴", "你", "我"):
            self.assertNotIn(forbidden, turn.facts)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["last_event"]["type"], "concede")
        self.assertEqual(data["last_event"]["actor"], "human")
        self.assertEqual(data["last_event"]["outcome"], "bot_won")
        view = self.game.public(data)
        self.assertTrue(view["finished"])
        self.assertEqual(view["outcome"], "bot_won")
        self.assertEqual(view["seat_scores"], [0, 0])
        self.assertIsNone(self.game.ai_delay(data))

    def test_pvp_concede_by_seat1_gives_the_win_to_seat0_and_keeps_scores(self):
        data = new_deck(self.game, DECK, pvp=True)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 1, self.rng)  # seat 0: 1-0
        flip(self.game, data, 2, self.rng)
        flip(self.game, data, 4, self.rng)  # 夏 vs 秋 -> seat 1 to move
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["scores"], {"human": 1, "ai": 0})
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("小白 认输了", turn.facts)
        self.assertIn("阿黑 拿下", turn.facts)
        self.assertIn("最终比分：阿黑 1 : 0 小白", turn.facts)
        for forbidden in ("伙伴", "你", "我"):
            self.assertNotIn(forbidden, turn.facts)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["scores"], {"human": 1, "ai": 0})
        self.assertEqual(data["last_event"]["actor"], "ai")
        view = self.game.public(data)
        self.assertEqual(view["outcome"], "user_won")
        self.assertEqual(view["seat_scores"], [1, 0])

    def test_pvp_concede_after_a_match_still_forfeits_from_the_current_side(self):
        # Seat 0 matches and therefore still has the turn -> seat 0 forfeits.
        data = new_deck(self.game, DECK, pvp=True)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 1, self.rng)
        self.assertEqual(data["scores"], {"human": 1, "ai": 0})
        self.assertEqual(data["next"], "human")
        turn = self.game.concede(data)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "ai")
        self.assertIn("阿黑 认输了", turn.facts)

        # Seat 1 matches and keeps the turn -> seat 1 forfeits, seat 0 wins.
        data = new_deck(self.game, DECK, pvp=True)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 2, self.rng)  # seat 0 misses -> seat 1
        flip(self.game, data, 1, self.rng)  # seat 1 opens 春 (mate 0 was seen)
        flip(self.game, data, 0, self.rng)  # seat 1 matches 0-1
        self.assertEqual(data["scores"], {"human": 0, "ai": 1})
        self.assertEqual(data["next"], "ai")
        turn = self.game.concede(data)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], "human")
        self.assertIn("小白 认输了", turn.facts)

    def test_pvp_concede_never_overwrites_a_finished_result(self):
        cases = [
            # (human, ai, next_side, expected)
            (4, 3, "human", "user_won"),
            (3, 4, "ai", "bot_won"),
            (3, 4, "human", "draw"),
            (4, 3, "ai", "draw"),
        ]
        for human, ai, next_side, expected in cases:
            data = near_end(self.game, human=human, ai=ai, next_side=next_side, pvp=True)
            flip(self.game, data, 14, self.rng)
            flip(self.game, data, 15, self.rng)
            self.assertEqual(data["status"], expected)
            before = copy.deepcopy(data)
            turn = self.game.concede(data)
            self.assertEqual(data, before)
            self.assertFalse(turn.finished)
            self.assertEqual(turn.outcome, "")
            self.assertIn("结束", turn.facts)
            self.assertNotIn("认输", turn.facts)

        data = new_deck(self.game, DECK, pvp=True)
        first = self.game.concede(data)
        self.assertEqual(first.outcome, "bot_won")
        before = copy.deepcopy(data)
        second = self.game.concede(data)
        self.assertEqual(data, before)
        self.assertFalse(second.finished)
        self.assertEqual(data["status"], "bot_won")

    def test_pvp_final_match_outcomes_follow_scores(self):
        # Seat 0 finishes and wins.
        data = near_end(self.game, human=4, ai=3, next_side="human", pvp=True)
        flip(self.game, data, 14, self.rng)
        last = flip(self.game, data, 15, self.rng)
        self.assertTrue(last.finished)
        self.assertEqual(last.outcome, "user_won")
        self.assertIn("阿黑获胜", last.facts)
        self.assertIn("阿黑 5 分，小白 3 分", last.facts)
        for forbidden in ("伙伴", "你", "我"):
            self.assertNotIn(forbidden, last.facts)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["scores"], {"human": 5, "ai": 3})
        self.assertEqual(self.game.public(data)["outcome"], "user_won")

        # Seat 1 finishes and wins.
        data = near_end(self.game, human=3, ai=4, next_side="ai", pvp=True)
        flip(self.game, data, 14, self.rng)
        last = flip(self.game, data, 15, self.rng)
        self.assertTrue(last.finished)
        self.assertEqual(last.outcome, "bot_won")
        self.assertIn("小白获胜", last.facts)
        self.assertIn("阿黑 3 分，小白 5 分", last.facts)
        for forbidden in ("伙伴", "你", "我"):
            self.assertNotIn(forbidden, last.facts)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["scores"], {"human": 3, "ai": 5})
        self.assertEqual(self.game.public(data)["outcome"], "bot_won")

        # Seat 0 finishes a drawn game.
        data = near_end(self.game, human=3, ai=4, next_side="human", pvp=True)
        flip(self.game, data, 14, self.rng)
        last = flip(self.game, data, 15, self.rng)
        self.assertEqual(last.outcome, "draw")
        self.assertIn("双方打成平手", last.facts)
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["scores"], {"human": 4, "ai": 4})

        # Seat 1 finishes a drawn game.
        data = near_end(self.game, human=4, ai=3, next_side="ai", pvp=True)
        flip(self.game, data, 14, self.rng)
        last = flip(self.game, data, 15, self.rng)
        self.assertEqual(last.outcome, "draw")
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["scores"], {"human": 4, "ai": 4})
        self.assertEqual(self.game.public(data)["outcome"], "draw")

    def test_pvp_full_games_match_scores_to_outcomes(self):
        seen = set()
        for seed in range(24):
            rng = random.Random(seed)
            picker = random.Random(seed + 99)
            data = self.game.start({}, rng)
            data["pvp"] = True
            data["seat_names"] = list(NAMES)
            steps = 0
            while data["status"] == "playing" and steps < 1500:
                legal = legal_indices(data)
                self.assertTrue(legal)
                turn = self.game.advance(data, {"index": picker.choice(legal)}, rng)
                self.assertEqual(bool(turn.finished), data["status"] != "playing")
                if not turn.finished:
                    self.assertIsNone(self.game.ai_delay(data))
                steps += 1
            self.assertLess(steps, 1500, seed)
            self.assertIn(data["status"], ("user_won", "bot_won", "draw"), seed)
            human, ai = data["scores"]["human"], data["scores"]["ai"]
            expected = "user_won" if human > ai else "bot_won" if ai > human else "draw"
            self.assertEqual(data["status"], expected, seed)
            self.assertEqual(sum(data["scores"].values()), TOTAL_PAIRS, seed)
            self.assertEqual(sum(1 for value in data["matched"] if value), TOTAL_CARDS, seed)
            view = self.game.public(data)
            self.assertEqual(view["outcome"], expected, seed)
            self.assertEqual(view["seat_scores"], [human, ai], seed)
            self.assertEqual(view["scores"], {"human": human, "ai": ai}, seed)
            self.assertTrue(view["finished"])
            self.assertEqual({card["state"] for card in view["cards"]}, {"matched"}, seed)
            seen.add(expected)
        self.assertEqual(seen, {"user_won", "bot_won", "draw"})

    def test_pvp_draw_comes_from_equal_final_scores(self):
        found = 0
        for seed in range(24):
            rng = random.Random(seed)
            picker = random.Random(seed + 99)
            data = self.game.start({}, rng)
            data["pvp"] = True
            data["seat_names"] = list(NAMES)
            while data["status"] == "playing":
                self.game.advance(data, {"index": picker.choice(legal_indices(data))}, rng)
            if data["status"] == "draw":
                found += 1
                self.assertEqual(data["scores"]["human"], data["scores"]["ai"])
        self.assertGreaterEqual(found, 1)


class PvpInteractionTests(unittest.TestCase):
    def setUp(self):
        self.game = MemoryDuelGame()
        self.rng = random.Random(3)

    def test_pvp_hint_is_read_only_and_names_the_seat_to_move(self):
        data = new_deck(self.game, DECK_TRAP, pvp=True)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertIn("提示", turn.facts)
        self.assertIn("阿黑", turn.facts)
        for forbidden in ("伙伴", "你", "我"):
            self.assertNotIn(forbidden, turn.facts)
        self.assertIsNone(self.game.public(data)["hint"])

        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 1, self.rng)  # seat 0 misses -> seat 1 to move
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("小白", turn.facts)
        self.assertNotIn("阿黑", turn.facts)
        for forbidden in ("伙伴", "你", "我"):
            self.assertNotIn(forbidden, turn.facts)
        self.assertIsNone(self.game.public(data)["hint"])

    def test_pvp_hint_suggests_a_known_pair_when_available(self):
        data = new_deck(self.game, DECK_TRAP, pvp=True)
        data["seen"][0] = data["seen"][2] = True  # 春 at 0/2 seen earlier
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("第 1 行第 1 列", turn.facts)
        self.assertIn("第 1 行第 3 列", turn.facts)
        self.assertIn("春", turn.facts)
        self.assertIn("阿黑", turn.facts)
        for forbidden in ("伙伴", "你", "我"):
            self.assertNotIn(forbidden, turn.facts)
        self.assertEqual(sorted(positions_in(turn.facts)), [0, 2])

        # On seat 1's turn the same known pair is offered under their name.
        data["next"] = "ai"
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("小白", turn.facts)
        self.assertEqual(sorted(positions_in(turn.facts)), [0, 2])

    def test_pvp_hint_with_open_card_uses_known_mate_or_stays_generic(self):
        data = new_deck(self.game, DECK_TRAP, pvp=True)
        flip(self.game, data, 0, self.rng)  # 春 opens; mate (2) unseen
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("阿黑", turn.facts)
        self.assertIn("另一张还没露过面", turn.facts)
        self.assertEqual(positions_in(turn.facts), [0])
        for symbol in SYMBOLS:
            if symbol != "春":
                self.assertNotIn(symbol, turn.facts)

        data["seen"][2] = True  # now the mate is public knowledge
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("刚才翻开的第 1 行第 1 列", turn.facts)
        self.assertIn("第 1 行第 3 列", turn.facts)
        self.assertEqual(sorted(positions_in(turn.facts)), [0, 2])
        self.assertIsNone(self.game.public(data)["hint"])

    def test_pvp_hint_without_any_known_card_is_a_friendly_instruction(self):
        data = new_deck(self.game, DECK, pvp=True)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("提示", turn.facts)
        self.assertIn("阿黑", turn.facts)
        self.assertEqual(positions_in(turn.facts), [])
        for symbol in SYMBOLS:
            self.assertNotIn(symbol, turn.facts)
        for forbidden in ("伙伴", "你", "我"):
            self.assertNotIn(forbidden, turn.facts)

    def test_pvp_hint_on_finished_or_stopped_game_is_inert(self):
        data = near_end(self.game, human=5, ai=2, next_side="human", pvp=True)
        flip(self.game, data, 14, self.rng)
        flip(self.game, data, 15, self.rng)
        self.assertEqual(data["status"], "user_won")
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertTrue(turn.generated)
        self.assertIn("结束", turn.facts)

        data = new_deck(self.game, DECK, pvp=True)
        self.game.concede(data)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertTrue(turn.generated)
        self.assertIn("结束", turn.facts)

    def test_pvp_hints_only_reference_public_information(self):
        for seed in range(6):
            rng = random.Random(seed + 50)
            picker = random.Random(seed + 90)
            data = self.game.start({}, rng)
            data["pvp"] = True
            data["seat_names"] = list(NAMES)
            steps = 0
            while data["status"] == "playing" and steps < 500:
                steps += 1
                before = copy.deepcopy(data)
                turn = self.game.hint(data)
                self.assertEqual(data, before)
                self.assertTrue(turn.generated)
                self.assertIsNone(self.game.public(data)["hint"])
                seen = data["seen"]
                cards = data["cards"]
                known_symbols = {cards[i] for i in range(TOTAL_CARDS) if seen[i]}
                mentioned = {symbol for symbol in SYMBOLS if symbol in turn.facts}
                self.assertTrue(mentioned <= known_symbols, (mentioned, known_symbols))
                for index in positions_in(turn.facts):
                    self.assertTrue(seen[index] or data["matched"][index] or data["open"] == index,
                                    (seed, steps, index, turn.facts))
                side = data["next"]
                name = NAMES[0] if side == "human" else NAMES[1]
                self.assertIn(name, turn.facts)
                for forbidden in ("伙伴", "你", "我"):
                    self.assertNotIn(forbidden, turn.facts)
                legal = legal_indices(data)
                self.game.advance(data, {"index": picker.choice(legal)}, rng)
            self.assertNotEqual(data["status"], "playing", seed)

    def test_pvp_ai_is_never_scheduled_or_called(self):
        data = new_deck(self.game, DECK, pvp=True)
        self.assertIsNone(self.game.ai_delay(data))
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 2, self.rng)  # mismatch -> seat 1 to move
        self.assertEqual(data["next"], "ai")
        self.assertIsNone(self.game.ai_delay(data))
        before = copy.deepcopy(data)
        turn = asyncio.run(self.game.ai_turn(data, FirstChoiceRng(), no_speak))
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertIn("双人", turn.facts)
        self.assertIsNone(self.game.ai_delay(data))

    def test_pvp_restart_keeps_pvp_flags_and_deals_a_fresh_round(self):
        data = near_end(self.game, human=5, ai=2, next_side="human", pvp=True)
        flip(self.game, data, 14, self.rng)
        flip(self.game, data, 15, self.rng)
        snapshot = self.game.public(data)
        self.assertTrue(snapshot["pvp"])
        fresh = self.game.restart({}, random.Random(9), snapshot)
        self.assertIs(fresh.get("pvp"), True)
        self.assertEqual(fresh["seat_names"], list(NAMES))
        self.assertEqual(fresh["next"], "human")
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(fresh["scores"], {"human": 0, "ai": 0})
        self.assertEqual((fresh["moves"], fresh["flips"], fresh["pairs_found"]), (0, 0, 0))
        self.assertEqual(fresh["matched"], [False] * TOTAL_CARDS)
        self.assertEqual(fresh["seen"], [False] * TOTAL_CARDS)
        self.assertIsNone(fresh["open"])
        self.assertIsNone(fresh["last_mismatch"])
        self.assertIsNone(fresh["hint"])
        self.assertEqual(len(fresh["cards"]), TOTAL_CARDS)
        self.assertEqual(sorted(fresh["cards"].count(symbol) for symbol in SYMBOLS), [2] * TOTAL_PAIRS)
        self.assertEqual(set(self.game.public(fresh)), set(PVP_PUBLIC_KEYS))
        self.assertIn("阿黑", self.game.opening(fresh).facts)
        self.assertEqual(fresh["cards"], self.game.start({}, random.Random(9))["cards"])

    def test_restart_for_solo_is_clean_and_has_no_pvp_fields(self):
        old = self.game.start({}, random.Random(4))
        snapshot = self.game.public(old)
        fresh = self.game.restart({}, random.Random(5), snapshot)
        self.assertNotIn("pvp", fresh)
        self.assertNotIn("seat_names", fresh)
        self.assertEqual(set(self.game.public(fresh)), set(PUBLIC_KEYS))
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(fresh["next"], "human")
        self.assertEqual(fresh["cards"], self.game.start({}, random.Random(5))["cards"])

        # A previous view marked pvp but with broken seat names still restarts safely.
        for bad_names in (None, [], ["only"], ["", "  "], "AB", [1, 2], [" A ", "B "]):
            view = {"pvp": True, "seat_names": bad_names}
            fresh = self.game.restart({}, random.Random(6), view)
            self.assertIs(fresh.get("pvp"), True)
            names = self.game.public(fresh)["seat_names"]
            self.assertEqual(len(names), 2)
            self.assertTrue(all(isinstance(name, str) and name.strip() for name in names))
            self.assertEqual(fresh["next"], "human")

    def test_restart_handles_non_dict_previous_views(self):
        for previous in (None, [], "bad", True, 5, {"pvp": False}, {"pvp": "yes"}):
            fresh = self.game.restart({}, random.Random(2), previous)
            self.assertNotIn("pvp", fresh)
            self.assertNotIn("seat_names", fresh)
            self.assertEqual(fresh["status"], "playing")
            self.assertEqual(set(self.game.public(fresh)), set(PUBLIC_KEYS))

    def test_pvp_public_scores_stay_absolute_for_both_viewers(self):
        data = near_end(self.game, human=3, ai=4, next_side="ai", pvp=True)
        flip(self.game, data, 14, self.rng)
        flip(self.game, data, 15, self.rng)  # seat 1 wins 5:3 -> bot_won
        view = self.game.public(data, "human")
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["outcome"], "bot_won")
        self.assertEqual(view["scores"], {"human": 3, "ai": 5})
        self.assertEqual(view["seat_scores"], [3, 5])
        self.assertEqual(view["seat_names"], list(NAMES))
        self.assertEqual(self.game.scene_details(view)["summary"], "记忆对决：小白以 5 比 3 战胜阿黑。")
        # public(viewer=...) never swaps anything; the core mirrors top-level outcomes.
        self.assertEqual(self.game.public(data, "ai"), view)

    def test_pvp_view_before_each_turn_and_after_mismatch(self):
        data = new_deck(self.game, DECK_TRAP, pvp=True)
        flip(self.game, data, 0, self.rng)
        view = self.game.public(data)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["open"], [0])
        self.assertIsNone(view["last_mismatch"])
        flip(self.game, data, 1, self.rng)
        view = self.game.public(data)
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["open"], [0, 1])
        self.assertIsNone(view["open_index"])
        self.assertEqual(view["last_mismatch"]["indices"], [0, 1])
        flip(self.game, data, 2, self.rng)  # seat 1's first flip clears the mismatch
        view = self.game.public(data)
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["open"], [2])
        self.assertEqual(view["open_index"], 2)
        self.assertIsNone(view["last_mismatch"])


class PvpBridgeAndSceneTests(unittest.TestCase):
    def setUp(self):
        self.game = MemoryDuelGame()
        self.rng = random.Random(5)

    def test_pvp_turn_state_maps_next_to_seats(self):
        data = new_deck(self.game, DECK_TRAP, pvp=True)
        room = SimpleNamespace(phase="playing", outcome="")
        info = pvp_turn_state(room, self.game.public(data))
        self.assertEqual(info, {"outcome": "", "terminal": False, "turn_seat": 0, "winner_seat": None})

        flip(self.game, data, 0, self.rng)  # first flip: still seat 0
        info = pvp_turn_state(room, self.game.public(data))
        self.assertEqual((info["turn_seat"], info["terminal"]), (0, False))

        flip(self.game, data, 1, self.rng)  # mismatch -> seat 1
        info = pvp_turn_state(room, self.game.public(data))
        self.assertEqual((info["turn_seat"], info["terminal"]), (1, False))

        flip(self.game, data, 2, self.rng)  # seat 1 opens 春
        info = pvp_turn_state(room, self.game.public(data))
        self.assertEqual((info["turn_seat"], info["terminal"]), (1, False))

        flip(self.game, data, 0, self.rng)  # seat 1 matches 春 -> keeps the turn
        self.assertEqual(data["scores"], {"human": 0, "ai": 1})
        info = pvp_turn_state(room, self.game.public(data))
        self.assertEqual((info["turn_seat"], info["terminal"]), (1, False))

        flip(self.game, data, 4, self.rng)
        flip(self.game, data, 5, self.rng)  # 秋 vs 冬 -> seat 0
        self.assertEqual(data["next"], "human")
        info = pvp_turn_state(room, self.game.public(data))
        self.assertEqual((info["turn_seat"], info["terminal"]), (0, False))

        turn = self.game.concede(data)  # seat 0 forfeits -> seat 1 wins
        self.assertEqual(turn.outcome, "bot_won")
        info = pvp_turn_state(SimpleNamespace(phase="ending", outcome="bot_won"), self.game.public(data))
        self.assertEqual(info["terminal"], True)
        self.assertIsNone(info["turn_seat"])
        self.assertEqual(info["winner_seat"], 1)
        self.assertEqual(info["outcome"], "bot_won")
        # Even while the room phase still says playing, a finished view is terminal.
        info = pvp_turn_state(SimpleNamespace(phase="playing", outcome=""), self.game.public(data))
        self.assertTrue(info["terminal"])
        self.assertIsNone(info["turn_seat"])
        self.assertEqual(info["winner_seat"], 1)

    def test_pvp_turn_state_on_final_matches_sets_winner_seat(self):
        cases = [
            (4, 3, "human", "user_won", 0),
            (3, 4, "ai", "bot_won", 1),
            (3, 4, "human", "draw", None),
            (4, 3, "ai", "draw", None),
        ]
        for human, ai, next_side, expected, winner_seat in cases:
            data = near_end(self.game, human=human, ai=ai, next_side=next_side, pvp=True)
            room = SimpleNamespace(phase="playing", outcome="")
            info = pvp_turn_state(room, self.game.public(data))
            self.assertEqual(info["turn_seat"], 0 if next_side == "human" else 1)
            flip(self.game, data, 14, self.rng)
            flip(self.game, data, 15, self.rng)
            self.assertEqual(data["status"], expected)
            view = self.game.public(data)
            info = pvp_turn_state(SimpleNamespace(phase="ending", outcome=expected), view)
            self.assertTrue(info["terminal"])
            self.assertIsNone(info["turn_seat"])
            self.assertEqual(info["winner_seat"], winner_seat, (expected, winner_seat))
            self.assertEqual(info["outcome"], expected)

    def _pvp_snapshot(self, data):
        view = self.game.public(data)
        return {
            "game": "memory_duel", "phase": "finished", "outcome": view["outcome"],
            "view": view, "pvp": True,
            "seats": [{"seat": 0, "name": NAMES[0]}, {"seat": 1, "name": NAMES[1]}],
        }

    def test_committed_scene_for_pvp_uses_seat_names_not_companion_words(self):
        game = self.game
        cases = []
        data = near_end(game, human=5, ai=2, next_side="human", pvp=True)
        flip(game, data, 14, self.rng)
        flip(game, data, 15, self.rng)
        cases.append((self._pvp_snapshot(data), "阿黑（席位 0）获胜", "user_won"))
        data = near_end(game, human=3, ai=4, next_side="ai", pvp=True)
        flip(game, data, 14, self.rng)
        flip(game, data, 15, self.rng)
        cases.append((self._pvp_snapshot(data), "小白（席位 1）获胜", "bot_won"))
        data = near_end(game, human=3, ai=4, next_side="human", pvp=True)
        flip(game, data, 14, self.rng)
        flip(game, data, 15, self.rng)
        cases.append((self._pvp_snapshot(data), "和棋", "draw"))

        for snapshot, expected_result, expected_outcome in cases:
            scene = committed_scene(snapshot, {"memory_duel": game})
            self.assertIsNotNone(scene)
            self.assertIs(scene["pvp"], True)
            self.assertEqual(scene["seat_names"], list(NAMES))
            self.assertEqual(scene["result"], expected_result)
            self.assertEqual(scene["outcome"], expected_outcome)
            self.assertEqual(scene["seats"], [{"seat": 0, "name": NAMES[0]}, {"seat": 1, "name": NAMES[1]}])
            self.assertIn("记忆对决", scene["summary"])
            serialized = json.dumps(scene, ensure_ascii=False)
            for forbidden in ("伙伴", "你赢了", "AI伙伴"):
                self.assertNotIn(forbidden, serialized)

        # A stopped table has no winner.
        data = new_deck(game, DECK, pvp=True)
        game.concede(data)
        snapshot = self._pvp_snapshot(data)
        snapshot["outcome"] = "stopped"
        scene = committed_scene(snapshot, {"memory_duel": game})
        self.assertEqual(scene["result"], "这局已收起")
        self.assertIsNone(scene["winner_seat"])

    def test_committed_scene_for_solo_keeps_existing_result_wording(self):
        game = self.game
        for human, ai, next_side, outcome, result in (
            (5, 2, "human", "user_won", "用户获胜"),
            (2, 5, "human", "bot_won", "你（AI伙伴）获胜"),
            (3, 4, "human", "draw", "和棋"),
        ):
            data = near_end(game, human=human, ai=ai, next_side=next_side)
            flip(game, data, 14, self.rng)
            flip(game, data, 15, self.rng)
            self.assertEqual(data["status"], outcome)
            view = game.public(data)
            snapshot = {"game": "memory_duel", "phase": "finished", "outcome": outcome, "view": view}
            scene = committed_scene(snapshot, {"memory_duel": game})
            self.assertNotIn("pvp", scene)
            self.assertEqual(scene["result"], result)
            self.assertEqual(scene["outcome"], outcome)
            self.assertEqual(scene["summary"], game.scene_details(view)["summary"])

    def test_scene_details_for_pvp_all_states(self):
        data = new_deck(self.game, DECK_TRAP, pvp=True)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["summary"], "记忆对决：阿黑 0 分、小白 0 分，已配对 0/8 对；轮到阿黑翻牌。")
        self.assertEqual(details["progress"], "0/8")
        self.assertIs(details["pvp"], True)
        self.assertEqual(details["seat_names"], list(NAMES))
        self.assertEqual(details["seat_scores"], [0, 0])
        self.assertEqual(details["next"], "human")
        self.assertEqual(details["status"], "playing")
        self.assertEqual(details["last_event"], "刚刚开局，16 张牌都还盖着")
        self.assertEqual(details["moves"], 0)
        self.assertEqual(details["flips"], 0)

        flip(self.game, data, 0, self.rng)
        details = self.game.scene_details(self.game.public(data))
        self.assertIn("阿黑翻开了第 1 行第 1 列的牌", details["last_event"])
        self.assertIn("轮到阿黑翻牌", details["summary"])

        flip(self.game, data, 1, self.rng)  # mismatch -> seat 1
        details = self.game.scene_details(self.game.public(data))
        self.assertIn("轮到小白翻牌", details["summary"])
        self.assertIn("阿黑翻出两张不同的牌", details["last_event"])

        flip(self.game, data, 2, self.rng)
        flip(self.game, data, 0, self.rng)  # seat 1 matches 春
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["scores"], {"human": 0, "ai": 1})
        self.assertEqual(details["seat_scores"], [0, 1])
        self.assertEqual(details["progress"], "1/8")
        self.assertIn("小白配对成功", details["last_event"])

        # Finished states (constructed through near_end to keep the board legal).
        for human, ai, next_side, expected, fragment in (
            (5, 2, "human", "user_won", "阿黑以 6 比 2 战胜小白"),
            (2, 5, "ai", "bot_won", "小白以 6 比 2 战胜阿黑"),
            (3, 4, "human", "draw", "阿黑与小白 4 比 4 打平"),
        ):
            data = near_end(self.game, human=human, ai=ai, next_side=next_side, pvp=True)
            flip(self.game, data, 14, self.rng)
            flip(self.game, data, 15, self.rng)
            details = self.game.scene_details(self.game.public(data))
            self.assertEqual(details["status"], expected)
            self.assertIn(fragment, details["summary"])
            self.assertEqual(details["progress"], "8/8")
            self.assertIn("配完最后一对", details["last_event"])

        data = new_deck(self.game, DECK, pvp=True)
        self.game.concede(data)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["status"], "bot_won")
        self.assertEqual(details["last_event"], "阿黑认输了")

    def test_scene_details_for_solo_all_states(self):
        data = new_deck(self.game, DECK)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["summary"], "记忆对决：你 0 分、伙伴 0 分，已配对 0/8 对；轮到你翻牌。")
        self.assertNotIn("pvp", details)
        self.assertNotIn("seat_names", details)

        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 2, self.rng)  # mismatch -> AI
        details = self.game.scene_details(self.game.public(data))
        self.assertIn("轮到伙伴翻牌", details["summary"])
        self.assertEqual(details["last_event"], "你翻出两张不同的牌，牌已经盖回去了")
        self.assertEqual(details["next"], "ai")

        cases = [
            (5, 2, "human", "user_won", "你以 6 比 2 战胜伙伴"),
            (2, 5, "human", "bot_won", "伙伴以 5 比 3 赢下这局"),
            (3, 4, "human", "draw", "你与伙伴 4 比 4 打平"),
        ]
        for human, ai, next_side, expected, fragment in cases:
            data = near_end(self.game, human=human, ai=ai, next_side=next_side)
            flip(self.game, data, 14, self.rng)
            flip(self.game, data, 15, self.rng)
            self.assertEqual(data["status"], expected)
            details = self.game.scene_details(self.game.public(data))
            self.assertEqual(details["status"], expected)
            self.assertIn(fragment, details["summary"])
            self.assertEqual(details["progress"], "8/8")
            self.assertIn("配完最后一对", details["last_event"])

        data = new_deck(self.game, DECK)
        self.game.concede(data)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["status"], "stopped")
        self.assertIn("这局已收起", details["summary"])
        self.assertEqual(details["last_event"], "这一局先收在这里")

    def test_scene_details_handles_empty_and_corrupt_views(self):
        self.assertIsNone(self.game.scene_details(None))
        self.assertIsNone(self.game.scene_details({}))
        broken_views = [
            {"x": 1},
            {"status": "nope", "next": "sideways", "scores": "bad", "pairs_found": "many",
             "moves": -1, "flips": "x", "hint": "x", "last_event": "x", "pvp": True,
             "seat_names": ["", None]},
        ]
        for broken in broken_views:
            details = self.game.scene_details(broken)
            self.assertIsInstance(details["summary"], str)
            self.assertIsInstance(details["progress"], str)
            self.assertIsInstance(details["last_event"], str)
            self.assertIsInstance(details["hint"], str)
            self.assertEqual(details["scores"], {"human": 0, "ai": 0})
            self.assertEqual(details["pairs_found"], 0)
            json.dumps(details, ensure_ascii=False)
        details = self.game.scene_details(broken_views[1])
        self.assertEqual(details["seat_names"], ["玩家 1", "玩家 2"])

    def test_scene_details_hint_text_is_exposed_from_public_view(self):
        data = new_deck(self.game, DECK_TRAP)
        data["seen"][0] = data["seen"][2] = True
        self.game.hint(data)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["hint"], data["hint"]["text"])
        self.assertIn("第 1 行第 1 列", details["hint"])
        # PvP never stores/echoes a hint highlight.
        pvp = new_deck(self.game, DECK_TRAP, pvp=True)
        pvp["seen"][0] = pvp["seen"][2] = True
        self.game.hint(pvp)
        self.assertEqual(self.game.scene_details(self.game.public(pvp))["hint"], "")


class SerializationAndRobustnessTests(unittest.TestCase):
    def setUp(self):
        self.game = MemoryDuelGame()
        self.rng = random.Random(11)

    def test_solo_state_survives_json_roundtrip_and_play_continues(self):
        data = new_deck(self.game, DECK)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 2, self.rng)  # mismatch -> AI
        reloaded = json.loads(json.dumps(data, ensure_ascii=False))
        self.assertEqual(reloaded, data)
        self.assertEqual(self.game.public(reloaded), self.game.public(data))
        asyncio.run(self.game.ai_turn(reloaded, FirstChoiceRng(), no_speak))
        asyncio.run(self.game.ai_turn(reloaded, FirstChoiceRng(), no_speak))
        self.assertEqual(reloaded["last_event"]["type"], "match")
        self.assertEqual(reloaded["scores"], {"human": 0, "ai": 1})
        self.assertEqual(reloaded["next"], "ai")
        original = copy.deepcopy(data)
        asyncio.run(self.game.ai_turn(original, FirstChoiceRng(), no_speak))
        asyncio.run(self.game.ai_turn(original, FirstChoiceRng(), no_speak))
        self.assertEqual(reloaded, original)

    def test_pvp_state_survives_json_roundtrip_with_flags_and_names(self):
        data = new_deck(self.game, DECK_TRAP, pvp=True)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 1, self.rng)
        reloaded = json.loads(json.dumps(data, ensure_ascii=False))
        self.assertEqual(reloaded, data)
        self.assertIs(reloaded["pvp"], True)
        self.assertEqual(reloaded["seat_names"], list(NAMES))
        self.assertEqual(self.game.public(reloaded), self.game.public(data))
        turn = flip(self.game, reloaded, 2, self.rng)
        self.assertIn("小白翻开", turn.facts)
        self.assertEqual(reloaded["next"], "ai")
        original = copy.deepcopy(data)
        flip(self.game, original, 2, self.rng)
        self.assertEqual(reloaded, original)

    def test_public_and_scene_views_are_json_serializable(self):
        for pvp in (False, True):
            data = new_deck(self.game, DECK_TRAP, pvp=pvp)
            for _ in range(8):
                view = self.game.public(data)
                self.assertEqual(json.loads(json.dumps(view, ensure_ascii=False)), view)
                details = self.game.scene_details(view)
                self.assertEqual(json.loads(json.dumps(details, ensure_ascii=False)), details)
                if data["status"] != "playing":
                    break
                legal = legal_indices(data)
                if legal:
                    flip(self.game, data, legal[0], self.rng)

    def test_advance_handles_corrupt_states_without_raising(self):
        cases = [
            {},
            {"next": "human"},
            {"cards": [], "matched": [False] * 16},
            {"cards": ["春"] * 16, "matched": None},
            {"cards": ["春"] * 16, "matched": [False] * 16, "next": "ai"},
        ]
        for position_in_cases, data in enumerate(cases):
            before = copy.deepcopy(data)
            turn = flip(self.game, data, 0)
            self.assertFalse(turn.finished)
            self.assertTrue(turn.facts)
            if position_in_cases < 4:
                self.assertEqual(data, before, position_in_cases)
        data = new_deck(self.game, DECK)
        data["status"] = "user_won"
        before = copy.deepcopy(data)
        self.game.advance(data, {"index": 0}, self.rng)
        self.assertEqual(data, before)

        # A missing 'open' key is tolerated as "no card open yet".
        data = new_deck(self.game, DECK)
        del data["open"]
        turn = flip(self.game, data, 0, self.rng)
        self.assertIn("翻开", turn.facts)
        self.assertEqual(data["open"], 0)

    def test_hint_handles_corrupt_states_without_raising(self):
        for data in ({}, {"cards": []}, {"cards": None, "matched": "x", "seen": "x"},
                     {"cards": ["春"] * 16, "matched": [True] * 16, "status": "playing"}):
            turn = self.game.hint(data)
            self.assertTrue(turn.generated)
            self.assertTrue(turn.facts)
        data = new_deck(self.game, DECK)
        data["hint_count"] = "many"
        data["seen"][0] = True
        turn = self.game.hint(data)
        self.assertTrue(turn.facts)
        self.assertEqual(data["hint_count"], 1)
        self.assertIsInstance(data["hint"]["indices"], list)

    def test_concede_handles_corrupt_and_unknown_input(self):
        for data in ({}, {"status": "weird"}, {"pvp": True, "status": "playing", "next": "unknown"}):
            turn = self.game.concede(data)
            self.assertTrue(turn.finished)
            self.assertIn(turn.outcome, ("stopped", "user_won", "bot_won"))
            self.assertIn("status", data)
        # Unknown next side defaults to the human side (seat 0).
        data = {"pvp": True, "status": "playing", "next": "??", "scores": {"human": 2, "ai": 1},
                "seat_names": ["A", "B"]}
        turn = self.game.concede(data)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertIsNone(self.game.ai_delay(data))

    def test_describe_action_and_public_are_safe_on_corrupt_input(self):
        self.assertIn("位置无效", self.game.describe_action(None, "x"))
        self.assertIn("位置无效", self.game.describe_action({}, {"index": 20}))
        self.assertIn("翻开", self.game.describe_action({}, {"index": 0}))
        self.assertIn("翻开", self.game.describe_action({"pvp": True, "next": "ai", "seat_names": ["A", "B"]},
                                                       {"index": 0}))
        self.assertEqual(self.game.public(None)["status"], "playing")
        self.assertIsNone(self.game.public([])["cards"][0]["symbol"])
        view = self.game.public({"status": "playing", "matched": [True] * 16, "scores": {"human": 6, "ai": 2}})
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["outcome"], "user_won")
        self.assertEqual(view["pairs_found"], 8)
        self.assertTrue(view["finished"])

    def test_scene_details_after_json_roundtrip_matches(self):
        data = new_deck(self.game, DECK, pvp=True)
        flip(self.game, data, 0, self.rng)
        flip(self.game, data, 2, self.rng)
        view = self.game.public(data)
        reloaded = json.loads(json.dumps(view, ensure_ascii=False))
        self.assertEqual(self.game.scene_details(reloaded), self.game.scene_details(view))
        self.assertEqual(reloaded["seat_names"], list(NAMES))
        self.assertEqual(reloaded["last_mismatch"]["symbols"], ["春", "夏"])

if __name__ == "__main__":
    unittest.main()
