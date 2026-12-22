"""Rules, public view safety and cross-game records for the memory match game."""
import copy
import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.game_api import PUZZLE_GAMES, Game
from astrbot_plugin_play_together.memory_game import (
    COLS,
    MAX_BEST_MOVES,
    MIN_BEST_MOVES,
    ROWS,
    SYMBOLS,
    TOTAL_CARDS,
    TOTAL_PAIRS,
    MemoryMatchGame,
    parse_flip,
    position,
)

PUBLIC_KEYS = {
    "total_pairs", "pairs_found", "moves", "flips", "best_moves", "open",
    "cards", "hint", "last_event", "last_mismatch",
}
CARD_KEYS = {"index", "row", "col", "state", "symbol"}
SOLVED_KEYS = (
    "cards", "matched", "open", "moves", "flips", "pairs_found", "best_moves",
    "hint", "hint_count", "last_event", "last_mismatch", "event_seq",
)
BAD_MOVES = (
    "", "   ", "abc", "{}", "[]", "null", "true", "false", '"3"', "NaN", "Infinity",
    "-1", "16", "1.0", "03", "3 4", '{"flip": null}', '{"flip": true}',
    '{"flip": false}', '{"flip": "3"}', '{"flip": 3.0}', '{"flip": -1}',
    '{"flip": 16}', '{"flip": 17}', '{"flip": 1e2}', '{"flip": [3]}',
    '{"flip": {"value": 3}}', '{"card": 3}', '{"index": 3}', '{"flip": 3} trailing',
    '{"flip": 3,}', '{"flip": 999999999999999999999999999999999999}',
    "{\"flip\": " + "9" * 500 + "}", "[" * 100 + "]" * 100,
    None, True, False, 3.0, [], ["3"], [3], (), {}, {"card": 3}, {"index": 3},
    {"flip": None}, {"flip": True}, {"flip": "3"}, {"flip": 3.0}, {"flip": -1},
    {"flip": 16}, {"flip": [3]}, {"flip": {"value": 3}},
)


class ShuffleProbe:
    """Records that start/restart actually delegates shuffling to the rng."""

    def __init__(self, seed=11):
        self.seen = []
        self._rng = random.Random(seed)

    def shuffle(self, items):
        self.seen.append(list(items))
        self._rng.shuffle(items)


class MemoryMatchTests(unittest.TestCase):
    def setUp(self):
        self.game = MemoryMatchGame()
        self.rng = random.Random(2025)
        self.data = self.game.start({}, self.rng)

    # ----------------------------------------------------------------- helpers
    def play(self, data, value, rng=None):
        text = value if isinstance(value, (str, dict)) and not isinstance(value, int) else json.dumps({"flip": value})
        return self.game.advance(data, text, rng or self.rng)

    def flip(self, data, index):
        return self.game.advance(data, json.dumps({"flip": index}), self.rng)

    def pair_indices(self, data, symbol):
        found = [index for index, value in enumerate(data["cards"]) if value == symbol]
        self.assertEqual(len(found), 2)
        return found

    def exposed_indices(self, view):
        return {index for index, card in enumerate(view["cards"]) if card["symbol"] is not None}

    def assert_visible(self, data, view, allowed):
        """Every card symbol outside ``allowed`` must be hidden and null."""
        allowed = set(allowed)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertEqual(len(view["cards"]), TOTAL_CARDS)
        self.assertEqual(view["open"], data["open"])
        self.assertEqual(self.exposed_indices(view), allowed)
        for index, card in enumerate(view["cards"]):
            self.assertEqual(set(card), CARD_KEYS, card)
            self.assertEqual(card["index"], index)
            self.assertEqual(card["row"], index // COLS)
            self.assertEqual(card["col"], index % COLS)
            if index in allowed:
                self.assertEqual(card["symbol"], data["cards"][index])
            else:
                self.assertIsNone(card["symbol"], index)
                self.assertEqual(card["state"], "hidden")

    def solve_all_pairs(self, data):
        last = None
        for symbol in SYMBOLS:
            first, second = self.pair_indices(data, symbol)
            self.assertFalse(self.flip(data, first).finished)
            last = self.flip(data, second)
        return last

    def assert_invariants(self, data):
        self.assertEqual(set(data), set(SOLVED_KEYS))
        view = self.game.public(data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertEqual(len(data["cards"]), TOTAL_CARDS)
        self.assertEqual(len(data["matched"]), TOTAL_CARDS)
        counts = {symbol: data["cards"].count(symbol) for symbol in SYMBOLS}
        self.assertTrue(all(count == 2 for count in counts.values()), counts)
        self.assertEqual(set(data["cards"]), set(SYMBOLS))
        self.assertEqual(sum(1 for value in data["matched"] if value), 2 * data["pairs_found"])
        self.assertEqual(view["pairs_found"], data["pairs_found"])
        self.assertEqual(view["total_pairs"], TOTAL_PAIRS)
        self.assertEqual(view["moves"], data["moves"])
        self.assertEqual(view["flips"], data["flips"])
        open_index = data["open"]
        self.assertEqual(view["open"], open_index)
        self.assertEqual(data["flips"], 2 * data["moves"] + (1 if open_index is not None else 0))
        if open_index is not None:
            self.assertTrue(0 <= open_index < TOTAL_CARDS)
            self.assertFalse(data["matched"][open_index])
            self.assertEqual(view["cards"][open_index]["state"], "open")
        mismatch = data["last_mismatch"]
        allowed = {index for index, value in enumerate(data["matched"]) if value}
        if open_index is not None:
            allowed.add(open_index)
        if mismatch is not None:
            self.assertEqual(len(mismatch["indices"]), 2)
            self.assertEqual(len(set(mismatch["indices"])), 2)
            for index, symbol in zip(mismatch["indices"], mismatch["symbols"]):
                self.assertFalse(data["matched"][index])
                self.assertNotEqual(index, open_index)
                self.assertEqual(data["cards"][index], symbol)
                self.assertEqual(view["cards"][index]["state"], "mismatch")
                allowed.add(index)
            self.assertEqual(view["last_mismatch"], mismatch)
        else:
            self.assertIsNone(view["last_mismatch"])
        self.assert_visible(data, view, allowed)
        # A hint may name an unmatched pair separately, but never changes cards.
        if data["hint"] is not None:
            hint = data["hint"]
            self.assertEqual(view["hint"], hint)
            first, second = hint["indices"]
            self.assertNotEqual(first, second)
            self.assertFalse(data["matched"][first])
            self.assertFalse(data["matched"][second])
            self.assertEqual(data["cards"][first], hint["symbol"])
            self.assertEqual(data["cards"][second], hint["symbol"])
            self.assertIn(hint["symbol"], hint["text"])
            # A hint may point at the open card or a card still shown as
            # part of the latest mismatch; only fully hidden hinted cards
            # must remain null in the card list.
            for index in (first, second):
                if index in allowed:
                    self.assertEqual(view["cards"][index]["symbol"], data["cards"][index])
                else:
                    self.assertIsNone(view["cards"][index]["symbol"])
                    self.assertEqual(view["cards"][index]["state"], "hidden")
        else:
            self.assertIsNone(view["hint"])
        self.assertEqual(view["best_moves"], data["best_moves"])
        event = view["last_event"]
        self.assertIn("seq", event)
        self.assertIn("type", event)

    # ---------------------------------------------------------------- metadata
    def test_game_contract_metadata_and_controls(self):
        game = self.game
        self.assertIsInstance(game, Game)
        self.assertEqual(game.category, PUZZLE_GAMES)
        self.assertEqual(game.name, "记忆翻牌")
        for alias in ("翻牌", "翻翻乐", "记忆配对", "memory"):
            self.assertIn(alias, game.aliases)
        self.assertEqual(game.web_script, "games/memory-match.js")
        self.assertEqual(len(game.icon), 1)
        self.assertEqual(game.duration, "2–5 分钟")
        self.assertTrue(game.description)
        controls = game.controls(self.data)
        self.assertEqual(controls["type"], "custom")
        self.assertEqual(controls["again_label"], "再翻一局")
        self.assertEqual(controls["concede_label"], "结束本局")
        self.assertIsNot(controls.get("hint"), False)
        self.assertIsInstance(game.quick_messages, (tuple, list))
        self.assertGreaterEqual(len(game.quick_messages), 3)
        for item in game.quick_messages:
            label, message = item
            self.assertTrue(label.strip() and message.strip())
        joined = "".join(label + message for label, message in game.quick_messages)
        self.assertTrue("牌" in joined or "记" in joined)

    # ------------------------------------------------------------------ dealing
    def test_start_deals_sixteen_cards_as_eight_pairs_using_rng_shuffle(self):
        self.assertEqual((ROWS, COLS, TOTAL_CARDS, TOTAL_PAIRS), (4, 4, 16, 8))
        self.assertEqual(len(SYMBOLS), 8)
        data = self.game.start({}, random.Random(7))
        cards = data["cards"]
        self.assertEqual(len(cards), 16)
        self.assertEqual(set(cards), set(SYMBOLS))
        for symbol in SYMBOLS:
            self.assertEqual(cards.count(symbol), 2, symbol)
        self.assertEqual(data["matched"], [False] * 16)
        self.assertIsNone(data["open"])
        self.assertEqual((data["moves"], data["flips"], data["pairs_found"]), (0, 0, 0))
        self.assertIsNone(data["best_moves"])
        self.assertIsNone(data["hint"])
        self.assertIsNone(data["last_mismatch"])
        self.assertEqual(data["last_event"], {"seq": 0, "type": "start"})
        self.assertEqual(set(data), set(SOLVED_KEYS))

        probe = ShuffleProbe(seed=12)
        shuffled = self.game.start({}, probe)
        self.assertEqual(len(probe.seen), 1)
        self.assertEqual(len(probe.seen[0]), 16)
        self.assertEqual(sorted(probe.seen[0]), sorted(shuffled["cards"]))
        self.assertEqual(sorted(shuffled["cards"]), sorted(symbol for symbol in SYMBOLS for _ in range(2)))

        # Same seed is deterministic, different seeds vary the layout.
        again = self.game.start({}, random.Random(7))
        self.assertEqual(again["cards"], cards)
        layouts = {tuple(self.game.start({}, random.Random(seed))["cards"]) for seed in range(12)}
        self.assertGreater(len(layouts), 1)

    # ------------------------------------------------------------- flipping
    def test_first_flip_stays_open_and_only_second_flip_counts_as_a_move(self):
        first, second = self.pair_indices(self.data, "春")
        turn = self.flip(self.data, first)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertTrue(turn.generated)
        self.assertEqual(self.data["open"], first)
        self.assertEqual((self.data["moves"], self.data["flips"], self.data["pairs_found"]), (0, 1, 0))
        self.assertFalse(self.data["matched"][first])
        view = self.game.public(self.data)
        self.assertEqual(view["cards"][first]["state"], "open")
        self.assertEqual(view["cards"][first]["symbol"], "春")
        self.assertEqual(view["last_event"]["type"], "first_flip")
        self.assertEqual(view["last_event"]["index"], first)
        self.assert_visible(self.data, view, {first})
        serialized = json.dumps(view, ensure_ascii=False)
        for symbol in set(SYMBOLS) - {"春"}:
            self.assertNotIn(symbol, serialized)

        # Flipping the same, still-open card is illegal and changes nothing.
        before = copy.deepcopy(self.data)
        turn = self.flip(self.data, first)
        self.assertEqual(self.data, before)
        self.assertFalse(turn.finished)
        self.assertIn("已经翻开", turn.facts)

        # The matching second card is what completes the move and pair.
        turn = self.flip(self.data, second)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertTrue(turn.generated)
        self.assertIsNone(self.data["open"])
        self.assertEqual((self.data["moves"], self.data["flips"], self.data["pairs_found"]), (1, 2, 1))
        self.assertTrue(self.data["matched"][first] and self.data["matched"][second])
        view = self.game.public(self.data)
        self.assertEqual(view["cards"][first]["state"], "matched")
        self.assertEqual(view["cards"][second]["state"], "matched")
        self.assertEqual(view["last_event"]["type"], "match")
        self.assertEqual(view["last_event"]["indices"], [first, second])
        self.assertEqual(view["last_event"]["symbol"], "春")
        self.assert_visible(self.data, view, {first, second})

        # A permanently matched card cannot be selected again.
        before = copy.deepcopy(self.data)
        turn = self.flip(self.data, first)
        self.assertEqual(self.data, before)
        self.assertFalse(turn.finished)
        self.assertIn("已经配对", turn.facts)
        before = copy.deepcopy(self.data)
        turn = self.flip(self.data, second)
        self.assertEqual(self.data, before)
        self.assertIn("已经配对", turn.facts)

    def test_mismatch_closes_both_cards_counts_one_move_and_can_be_followed(self):
        first, partner = self.pair_indices(self.data, "春")
        other, other_partner = self.pair_indices(self.data, "夏")
        self.flip(self.data, first)
        turn = self.flip(self.data, other)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIsNone(self.data["open"])
        self.assertEqual((self.data["moves"], self.data["flips"], self.data["pairs_found"]), (1, 2, 0))
        self.assertFalse(self.data["matched"][first])
        self.assertFalse(self.data["matched"][other])
        self.assertEqual(self.data["hint"], None)

        view = self.game.public(self.data)
        mismatch = view["last_mismatch"]
        self.assertIsNotNone(mismatch)
        self.assertEqual(mismatch["seq"], view["last_event"]["seq"])
        self.assertEqual(mismatch["indices"], [first, other])
        self.assertEqual(mismatch["symbols"], ["春", "夏"])
        self.assertEqual(view["last_event"]["type"], "mismatch")
        self.assertEqual(view["cards"][first]["state"], "mismatch")
        self.assertEqual(view["cards"][other]["state"], "mismatch")
        self.assertEqual(view["cards"][first]["symbol"], "春")
        self.assertEqual(view["cards"][other]["symbol"], "夏")
        self.assert_visible(self.data, view, {first, other})
        serialized = json.dumps(view, ensure_ascii=False)
        for symbol in set(SYMBOLS) - {"春", "夏"}:
            self.assertNotIn(symbol, serialized)

        # The next flip is a fresh first card; the old mismatch preview clears
        # immediately and no extra move is charged for the cover-up.
        turn = self.flip(self.data, first)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["open"], first)
        self.assertIsNone(self.data["last_mismatch"])
        self.assertEqual((self.data["moves"], self.data["flips"], self.data["pairs_found"]), (1, 3, 0))
        view = self.game.public(self.data)
        self.assertIsNone(view["last_mismatch"])
        self.assertEqual(view["cards"][first]["state"], "open")
        self.assertEqual(view["cards"][other]["state"], "hidden")
        self.assertIsNone(view["cards"][other]["symbol"])
        self.assertEqual(view["last_event"]["type"], "first_flip")
        self.assert_visible(self.data, view, {first})

        # Remembering the partner now completes the pair and costs the second move.
        turn = self.flip(self.data, partner)
        self.assertFalse(turn.finished)
        self.assertEqual((self.data["moves"], self.data["flips"], self.data["pairs_found"]), (2, 4, 1))
        self.assertTrue(self.data["matched"][first] and self.data["matched"][partner])
        self.assertFalse(self.data["matched"][other])
        self.assertEqual(self.game.public(self.data)["last_event"]["type"], "match")

    def test_mismatch_followed_by_its_own_partner_can_match(self):
        first, partner = self.pair_indices(self.data, "秋")
        other, _ = self.pair_indices(self.data, "冬")
        self.flip(self.data, first)
        self.flip(self.data, other)
        self.assertEqual(self.data["moves"], 1)
        self.flip(self.data, first)
        turn = self.flip(self.data, partner)
        self.assertFalse(turn.finished)
        self.assertEqual((self.data["moves"], self.data["flips"], self.data["pairs_found"]), (2, 4, 1))
        self.assertTrue(self.data["matched"][first] and self.data["matched"][partner])
        self.assertIsNone(self.data["last_mismatch"])

    # ------------------------------------------------------ malformed inputs
    def test_malformed_and_out_of_range_inputs_never_change_state(self):
        # At the start (no open card).
        for text in BAD_MOVES:
            before = copy.deepcopy(self.data)
            with self.subTest(text=str(text)[:60]):
                turn = self.game.advance(self.data, text, self.rng)
                self.assertEqual(self.data, before)
                self.assertFalse(turn.finished)
                self.assertTrue(turn.facts)
        # With a first card open the same invalid inputs leave it open.
        first, _ = self.pair_indices(self.data, "梅")
        self.flip(self.data, first)
        for text in BAD_MOVES:
            before = copy.deepcopy(self.data)
            with self.subTest(open_text=str(text)[:60]):
                turn = self.game.advance(self.data, text, self.rng)
                self.assertEqual(self.data, before)
                self.assertFalse(turn.finished)
        self.assertEqual(self.data["open"], first)
        self.assertEqual((self.data["moves"], self.data["flips"]), (0, 1))

    def test_plain_integer_and_json_payloads_are_equivalent(self):
        first, second = self.pair_indices(self.data, "兰")
        self.assertEqual(parse_flip(first), first)
        self.assertEqual(parse_flip({"flip": first}), first)
        self.assertEqual(parse_flip(f'  {{"flip": {first}}}  '), first)
        self.assertEqual(parse_flip(str(first)), first)
        self.assertIsNone(parse_flip(True))
        self.assertIsNone(parse_flip(3.0))
        self.assertIsNone(parse_flip(-1))
        self.assertIsNone(parse_flip(TOTAL_CARDS))

        data = self.data
        self.game.advance(data, str(first), self.rng)
        self.assertEqual(data["open"], first)
        self.game.advance(data, json.dumps({"flip": second}), self.rng)
        self.assertEqual(data["pairs_found"], 1)
        self.assertTrue(data["matched"][first] and data["matched"][second])
        self.assertEqual((data["moves"], data["flips"]), (1, 2))

    # --------------------------------------------------------------- end state
    def test_all_eight_pairs_finish_with_puzzle_win_and_best_moves(self):
        self.assertIsNone(self.game.public(self.data)["best_moves"])
        last = None
        for count, symbol in enumerate(SYMBOLS, start=1):
            first, second = self.pair_indices(self.data, symbol)
            opened = self.flip(self.data, first)
            self.assertFalse(opened.finished)
            self.assertEqual(self.data["pairs_found"], count - 1)
            last = self.flip(self.data, second)
            self.assertTrue(last.generated)
            self.assertEqual(self.data["pairs_found"], count)
            if count < TOTAL_PAIRS:
                self.assertFalse(last.finished)
                self.assertEqual(last.outcome, "")
                self.assertIsNone(self.data["best_moves"])
            else:
                self.assertTrue(last.finished)
                self.assertEqual(last.outcome, "puzzle_win")
                self.assertEqual(last.feeling, "impressed")
        self.assertEqual((self.data["moves"], self.data["flips"], self.data["pairs_found"]), (8, 16, 8))
        self.assertEqual(self.data["best_moves"], 8)
        self.assertIsNone(self.data["open"])
        self.assertTrue(all(self.data["matched"]))
        view = self.game.public(self.data)
        self.assertEqual(view["pairs_found"], 8)
        self.assertEqual(view["total_pairs"], 8)
        self.assertEqual(view["moves"], 8)
        self.assertEqual(view["flips"], 16)
        self.assertEqual(view["best_moves"], 8)
        self.assertEqual(view["last_event"]["type"], "win")
        self.assertEqual(view["last_event"]["indices"], last_pair(self.data))
        self.assertEqual(view["last_event"]["symbol"], "菊")
        self.assertTrue(view["last_event"]["new_best"])
        self.assertIsNone(view["last_mismatch"])
        self.assertIsNone(view["hint"])
        self.assertEqual(self.exposed_indices(view), set(range(16)))
        self.assertTrue(all(card["state"] == "matched" for card in view["cards"]))

        # Completed games reject further moves, hints and restarts without
        # changing the finished rule state.
        before = copy.deepcopy(self.data)
        turn = self.flip(self.data, 0)
        self.assertEqual(self.data, before)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        turn = self.flip(self.data, 15)
        self.assertEqual(self.data, before)
        self.assertTrue(turn.finished)
        turn = self.game.hint(self.data)
        self.assertEqual(self.data, before)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")

    # ------------------------------------------------------------ public view
    def test_public_view_whitelist_never_leaks_hidden_faces(self):
        view = self.game.public(self.data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertEqual(
            set(view),
            {"total_pairs", "pairs_found", "moves", "flips", "best_moves", "open",
             "cards", "hint", "last_event", "last_mismatch"},
        )
        for private in ("cards_raw", "matched", "deck", "event_seq", "hint_count", "rng", "answer"):
            self.assertNotIn(private, view)
        self.assert_visible(self.data, view, set())
        serialized = json.dumps(view, ensure_ascii=False)
        for symbol in SYMBOLS:
            self.assertNotIn(symbol, serialized)

        # Mutating the returned view must not corrupt private state.
        view["cards"][0]["state"] = "matched"
        view["cards"][0]["symbol"] = "春"
        view["last_event"]["type"] = "hack"
        view["hint"] = {"indices": [0, 1], "symbol": "春", "text": "fake"}
        fresh = self.game.public(self.data)
        self.assert_visible(self.data, fresh, set())
        self.assertEqual(fresh["last_event"], {"seq": 0, "type": "start"})
        self.assertIsNone(fresh["hint"])

        # After a first flip only that card's symbol is visible anywhere.
        first, partner = self.pair_indices(self.data, "竹")
        self.flip(self.data, first)
        view = self.game.public(self.data)
        self.assert_visible(self.data, view, {first})
        serialized = json.dumps(view, ensure_ascii=False)
        for symbol in set(SYMBOLS) - {"竹"}:
            self.assertNotIn(symbol, serialized)
        self.assertEqual(view["cards"][first]["state"], "open")
        self.assertEqual(view["last_event"]["symbol"], "竹")
        self.assertNotIn("matched", view)

        # After the second flip the matched pair is public and nothing else.
        self.flip(self.data, partner)
        view = self.game.public(self.data)
        self.assert_visible(self.data, view, {first, partner})
        self.assertEqual(view["cards"][first]["state"], "matched")
        self.assertEqual(view["cards"][partner]["state"], "matched")
        serialized = json.dumps(view, ensure_ascii=False)
        for symbol in set(SYMBOLS) - {"竹"}:
            self.assertNotIn(symbol, serialized)

    # -------------------------------------------------------------------- hint
    def test_hint_reveals_one_pairable_pair_without_changing_the_board(self):
        before = copy.deepcopy(self.data)
        turn = self.game.hint(self.data)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertIn("提示", turn.facts)
        for key in ("cards", "matched", "open", "moves", "flips", "pairs_found",
                    "best_moves", "last_mismatch"):
            self.assertEqual(self.data[key], before[key], key)
        self.assertEqual(self.data["hint_count"], 1)

        view = self.game.public(self.data)
        hint = view["hint"]
        self.assertIsNotNone(hint)
        self.assertEqual(set(hint), {"indices", "symbol", "text"})
        first, second = hint["indices"]
        self.assertNotEqual(first, second)
        self.assertTrue(0 <= first < TOTAL_CARDS and 0 <= second < TOTAL_CARDS)
        self.assertFalse(self.data["matched"][first])
        self.assertFalse(self.data["matched"][second])
        self.assertEqual(self.data["cards"][first], hint["symbol"])
        self.assertEqual(self.data["cards"][second], hint["symbol"])
        self.assertIn(hint["symbol"], hint["text"])
        self.assertIn("第", hint["text"])
        self.assertIn("行", hint["text"])
        # Hint text reveals the pair intentionally; the card list itself still
        # keeps hinted, face-down cards null and hidden.
        self.assertIsNone(view["cards"][first]["symbol"])
        self.assertIsNone(view["cards"][second]["symbol"])
        self.assertEqual(view["cards"][first]["state"], "hidden")
        self.assertEqual(view["cards"][second]["state"], "hidden")
        self.assertEqual(view["last_event"]["type"], "hint")
        self.assertEqual(view["last_event"]["indices"], [first, second])
        self.assertEqual(view["last_event"]["symbol"], hint["symbol"])
        self.assert_visible(self.data, view, set())
        self.assertIn(hint["symbol"], json.dumps(view, ensure_ascii=False))
        for symbol in set(SYMBOLS) - {hint["symbol"]}:
            self.assertNotIn(symbol, json.dumps(view, ensure_ascii=False))

        # Actually using the hinted pair costs exactly one move (two flips) and
        # clears the stale hint once the pair is matched.
        self.flip(self.data, first)
        self.assertIsNotNone(self.game.public(self.data)["hint"])
        self.assertFalse(self.flip(self.data, second).finished)
        self.assertEqual((self.data["moves"], self.data["flips"], self.data["pairs_found"]), (1, 2, 1))
        self.assertIsNone(self.data["hint"])
        self.assertIsNone(self.game.public(self.data)["hint"])

    def test_hint_cycles_through_unmatched_pairs_and_targets_open_partner(self):
        data = self.game.start({}, random.Random(44))
        seen = []
        for _ in range(len(SYMBOLS)):
            before = copy.deepcopy(data)
            self.game.hint(data)
            for key in ("cards", "matched", "open", "moves", "flips", "pairs_found", "best_moves"):
                self.assertEqual(data[key], before[key], key)
            hint = self.game.public(data)["hint"]
            self.assertIsNotNone(hint)
            first, second = hint["indices"]
            self.assertEqual(data["cards"][first], data["cards"][second])
            self.assertEqual(data["cards"][first], hint["symbol"])
            seen.append((first, second))
        self.assertEqual(len(set(seen)), len(SYMBOLS))
        self.assertEqual({index for pair in seen for index in pair}, set(range(TOTAL_CARDS)))
        self.assertEqual((data["moves"], data["flips"], data["pairs_found"]), (0, 0, 0))

        # With one card open, the hint names that card's own partner.
        data = self.game.start({}, random.Random(45))
        opened = 5
        partner = next(index for index in range(TOTAL_CARDS)
                       if index != opened and data["cards"][index] == data["cards"][opened])
        self.flip(data, opened)
        before = copy.deepcopy(data)
        self.game.hint(data)
        for key in ("cards", "matched", "open", "moves", "flips", "pairs_found", "best_moves"):
            self.assertEqual(data[key], before[key], key)
        view = self.game.public(data)
        self.assertEqual(set(view["hint"]["indices"]), {opened, partner})
        self.assertEqual(view["hint"]["symbol"], data["cards"][opened])
        self.assertIn("翻开", view["hint"]["text"])
        self.assertEqual(data["open"], opened)
        turn = self.flip(data, partner)
        self.assertFalse(turn.finished)
        self.assertEqual((data["moves"], data["flips"], data["pairs_found"]), (1, 2, 1))
        self.assertIsNone(data["hint"])

        # Matching a hinted pair's neighbour leaves the hint valid; matching the
        # hinted pair clears it.
        data = self.game.start({}, random.Random(46))
        self.game.hint(data)
        hinted = self.game.public(data)["hint"]["indices"]
        other_symbol = next(symbol for symbol in SYMBOLS if symbol != data["cards"][hinted[0]])
        other = self.pair_indices(data, other_symbol)
        self.flip(data, other[0])
        self.flip(data, other[1])
        self.assertEqual(data["hint"]["indices"], hinted)
        self.assertEqual(self.game.public(data)["hint"]["indices"], hinted)
        self.assertEqual(data["hint_count"], 1)

    # ---------------------------------------------------------------- restart
    def test_restart_carries_only_valid_best_moves_and_resets_everything_else(self):
        final_turn = self.solve_all_pairs(self.data)
        self.assertTrue(final_turn.finished)
        view = self.game.public(self.data)
        self.assertEqual(view["best_moves"], 8)

        probe = ShuffleProbe(seed=21)
        restarted = self.game.restart({}, probe, view)
        self.assertEqual(len(probe.seen), 1)
        self.assertEqual(len(probe.seen[0]), TOTAL_CARDS)
        self.assertEqual(restarted["best_moves"], 8)
        self.assertEqual(set(restarted), set(SOLVED_KEYS))
        self.assertEqual((restarted["moves"], restarted["flips"], restarted["pairs_found"]), (0, 0, 0))
        self.assertIsNone(restarted["open"])
        self.assertIsNone(restarted["hint"])
        self.assertIsNone(restarted["last_mismatch"])
        self.assertEqual(restarted["matched"], [False] * TOTAL_CARDS)
        self.assertEqual(restarted["last_event"], {"seq": 0, "type": "start"})
        self.assertEqual(restarted["event_seq"], 0)
        self.assertEqual(restarted["hint_count"], 0)
        for symbol in SYMBOLS:
            self.assertEqual(restarted["cards"].count(symbol), 2)

        # Valid boundary values.
        for value in (MIN_BEST_MOVES, 9, 37, 150, MAX_BEST_MOVES):
            with self.subTest(valid=value):
                fresh = self.game.restart({}, random.Random(1), {"best_moves": value})
                self.assertEqual(fresh["best_moves"], value)
        # Invalid values (including booleans, strings, floats and impossible
        # records) are ignored rather than trusted.
        for value in (MIN_BEST_MOVES - 1, 0, -1, -99, MAX_BEST_MOVES + 1, 10 ** 12,
                      True, False, "8", "9", 8.0, 8.5, None, [], [9], {}, {"value": 9}):
            with self.subTest(invalid=value):
                fresh = self.game.restart({}, random.Random(1), {"best_moves": value})
                self.assertIsNone(fresh["best_moves"])
        self.assertIsNone(self.game.restart({}, random.Random(1), None)["best_moves"])
        self.assertIsNone(self.game.restart({}, random.Random(1), {})["best_moves"])
        self.assertIsNone(self.game.restart({}, random.Random(1), [])["best_moves"])

        # Nothing else from previous_view is trusted.
        forged = {"best_moves": 13, "moves": 99, "flips": 99, "pairs_found": 7,
                  "open": 3, "matched": [True] * TOTAL_CARDS, "cards": ["春"] * TOTAL_CARDS,
                  "hint": {"indices": [0, 1], "symbol": "春", "text": "伪造"},
                  "last_mismatch": {"seq": 9, "indices": [0, 1], "symbols": ["春", "春"]}}
        clean = self.game.restart({}, random.Random(2), forged)
        self.assertEqual(clean["best_moves"], 13)
        self.assertEqual((clean["moves"], clean["flips"], clean["pairs_found"]), (0, 0, 0))
        self.assertIsNone(clean["open"])
        self.assertIsNone(clean["hint"])
        self.assertIsNone(clean["last_mismatch"])
        self.assertFalse(any(clean["matched"]))
        self.assertEqual(sorted(clean["cards"]), sorted(symbol for symbol in SYMBOLS for _ in range(2)))

    def test_best_moves_keeps_the_lower_record_when_a_later_game_is_worse(self):
        self.game.hint(self.data)
        self.game.hint(self.data)
        data = self.data
        first, partner = self.pair_indices(data, "春")
        other, _ = self.pair_indices(data, "夏")
        # One deliberate mismatch + all eight pairs = 9 moves.
        self.flip(data, first)
        self.flip(data, other)
        self.assertEqual(data["moves"], 1)
        self.flip(data, first)
        self.flip(data, partner)
        for symbol in SYMBOLS:
            if symbol == "春":
                continue
            a, b = self.pair_indices(data, symbol)
            self.flip(data, a)
            last = self.flip(data, b)
        self.assertTrue(last.finished)
        self.assertEqual((data["moves"], data["flips"], data["pairs_found"]), (9, 18, 8))
        self.assertEqual(data["best_moves"], 9)
        view = self.game.public(data)
        self.assertTrue(view["last_event"]["new_best"])
        self.assertEqual(view["best_moves"], 9)

        # Carry 8 across, then finish the next game in 9 moves: keep 8.
        data = self.game.restart({}, random.Random(8), {"best_moves": 8})
        first, partner = self.pair_indices(data, "秋")
        other, _ = self.pair_indices(data, "冬")
        self.flip(data, first)
        self.flip(data, other)
        self.flip(data, first)
        self.flip(data, partner)
        for symbol in SYMBOLS:
            if symbol == "秋":
                continue
            a, b = self.pair_indices(data, symbol)
            self.flip(data, a)
            last = self.flip(data, b)
        self.assertTrue(last.finished)
        self.assertEqual(data["moves"], 9)
        self.assertEqual(data["best_moves"], 8)
        view = self.game.public(data)
        self.assertEqual(view["best_moves"], 8)
        self.assertFalse(view["last_event"]["new_best"])
        self.assertIn("8", last.facts)

        # A later, better game (8 flawless moves) lowers the record from 12.
        carried = self.game.restart({}, random.Random(12), {"best_moves": 12})
        last = self.solve_all_pairs(carried)
        self.assertTrue(last.finished)
        self.assertEqual(carried["moves"], 8)
        self.assertEqual(carried["best_moves"], 8)
        self.assertTrue(self.game.public(carried)["last_event"]["new_best"])
        carried_view = self.game.public(carried)
        self.assertEqual(self.game.restart({}, random.Random(13), carried_view)["best_moves"], 8)

        # Tying the existing record does not claim a new record.
        tied = self.game.restart({}, random.Random(14), {"best_moves": 8})
        self.solve_all_pairs(tied)
        self.assertEqual(tied["best_moves"], 8)
        self.assertFalse(self.game.public(tied)["last_event"]["new_best"])

    # ---------------------------------------------------------------- concede
    def test_concede_stops_without_mutating_and_keeps_carried_best(self):
        data = self.game.restart({}, random.Random(17), {"best_moves": 11})
        first, partner = self.pair_indices(data, "春")
        self.flip(data, first)
        self.flip(data, partner)
        self.game.hint(data)
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertEqual(data, before)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(turn.feeling, "relaxed")
        self.assertTrue(turn.generated)
        self.assertIn("1/8", turn.facts)
        self.assertIn("1 步", turn.facts)
        self.assertEqual(turn.outcome, "stopped")
        view = self.game.public(data)
        self.assertEqual(view["pairs_found"], 1)
        self.assertEqual(view["best_moves"], 11)
        self.assertEqual(self.game.restart({}, random.Random(18), view)["best_moves"], 11)
        # Conceding on a fresh game without a record stays None.
        fresh = self.game.start({}, random.Random(19))
        turn = self.game.concede(fresh)
        self.assertEqual(turn.outcome, "stopped")
        self.assertTrue(turn.finished)
        self.assertIsNone(self.game.public(fresh)["best_moves"])

    # ----------------------------------------------------- instructions / chat
    def test_instructions_describe_action_and_scene_details(self):
        instructions = self.game.instructions(self.data)
        self.assertIsInstance(instructions, str)
        for token in ("16", "8 对", "puzzle_win", "stopped", "flip", "提示", "best_moves"):
            self.assertIn(token, instructions)
        self.assertNotIn("春", instructions)

        first, second = self.pair_indices(self.data, "春")
        row, col = divmod(second, COLS)
        described = self.game.describe_action(self.data, json.dumps({"flip": second}))
        self.assertIn("翻开", described)
        self.assertIn(f"第 {row + 1} 行第 {col + 1} 列", described)
        self.assertIn("第", self.game.describe_action(self.data, str(first)))
        for bad in ("", "abc", "{}", '{"flip": 99}', '{"flip": true}', "null", None):
            text = self.game.describe_action(self.data, bad)
            self.assertTrue(text)
            self.assertIn("翻牌", text)
        self.flip(self.data, second)
        self.assertIn("已经翻开", self.game.describe_action(self.data, str(second)))
        self.flip(self.data, first)
        self.assertIn("已经配对", self.game.describe_action(self.data, str(second)))

        # scene_details works from the public view only and reports progress.
        data = self.game.start({}, random.Random(60))
        view = self.game.public(data)
        scene = self.game.scene_details(view)
        self.assertIsInstance(scene, dict)
        self.assertEqual(scene["pairs_found"], 0)
        self.assertEqual(scene["total_pairs"], 8)
        self.assertEqual(scene["moves"], 0)
        self.assertEqual(scene["flips"], 0)
        self.assertIsNone(scene["best_moves"])
        self.assertIn("0/8", scene["summary"])
        self.assertIn("步数 0", scene["summary"])
        self.assertIn("翻牌 0 次", scene["summary"])
        self.assertEqual(scene["last_event"], "刚刚开局，牌都还盖着")
        self.assertEqual(scene["hint"], "")
        self.assertNotIn("春", json.dumps(scene, ensure_ascii=False))
        self.assertIsNone(self.game.scene_details(None))
        self.assertIsNone(self.game.scene_details("not a view"))

        a, b = self.pair_indices(data, "春")
        self.flip(data, a)
        scene = self.game.scene_details(self.game.public(data))
        self.assertEqual(scene["flips"], 1)
        self.assertEqual(scene["moves"], 0)
        self.assertIn("翻开", scene["last_event"])
        self.assertIn("翻牌 1 次", scene["summary"])
        self.flip(data, b)
        scene = self.game.scene_details(self.game.public(data))
        self.assertEqual((scene["pairs_found"], scene["moves"], scene["flips"]), (1, 1, 2))
        self.assertIn("1/8", scene["summary"])
        self.assertIn("配对成功", scene["last_event"])

        c, d = self.pair_indices(data, "夏")
        self.flip(data, c)
        self.flip(data, d)
        self.assertEqual((data["pairs_found"], data["moves"], data["flips"]), (2, 2, 4))
        # Open one card of a third pair, then mismatch it with a fourth symbol.
        other, _ = self.pair_indices(data, "秋")
        stranger, _ = self.pair_indices(data, "冬")
        self.flip(data, other)
        self.flip(data, stranger)
        scene = self.game.scene_details(self.game.public(data))
        self.assertEqual(scene["moves"], 3)
        self.assertEqual(scene["flips"], 6)
        self.assertIn("盖回", scene["last_event"])

        data = self.game.start({}, random.Random(61))
        self.game.hint(data)
        view = self.game.public(data)
        scene = self.game.scene_details(view)
        self.assertEqual(scene["hint"], view["hint"]["text"])
        self.assertIn("提示", scene["last_event"])

        solved = self.game.start({}, random.Random(62))
        self.solve_all_pairs(solved)
        view = self.game.public(solved)
        scene = self.game.scene_details(view)
        self.assertIn("8/8", scene["summary"])
        self.assertIn("最佳纪录 8 步", scene["summary"])
        self.assertIn("全部 8 对配对完成", scene["last_event"])
        self.assertEqual(scene["best_moves"], 8)

    # ------------------------------------------------------ randomized stress
    def test_random_legal_and_illegal_play_keeps_invariants_and_finishes(self):
        rng = random.Random(2026)
        game = MemoryMatchGame()
        data = game.start({}, rng)
        self.assert_invariants(data)
        malformed = ("", "{}", '{"flip": 99}', '{"flip": true}', "nope", None)
        steps = 0
        while data["pairs_found"] < TOTAL_PAIRS and steps < 300:
            steps += 1
            before = copy.deepcopy(data)
            view = game.public(data)
            if steps % 11 == 0:
                # Invalid input must be a true no-op.
                turn = game.advance(data, malformed[steps % len(malformed)], rng)
                self.assertEqual(data, before)
                self.assertFalse(turn.finished)
                game.hint(data)
                self.assert_invariants(data)
                # Hints never move the game forward.
                self.assertEqual(data["pairs_found"], before["pairs_found"])
                continue
            if data["open"] is None:
                candidates = [index for index in range(TOTAL_CARDS) if not data["matched"][index]]
                index = rng.choice(candidates)
            else:
                open_index = data["open"]
                partner = next(i for i in range(TOTAL_CARDS)
                               if i != open_index and data["cards"][i] == data["cards"][open_index])
                closed = [index for index in range(TOTAL_CARDS)
                          if not data["matched"][index] and index != open_index]
                index = partner if rng.random() < 0.7 else rng.choice(closed)
            turn = game.advance(data, json.dumps({"flip": index}), rng)
            self.assertTrue(turn.facts)
            self.assert_invariants(data)
            if before["open"] is None:
                self.assertEqual(data["moves"], before["moves"])
                self.assertEqual(data["flips"], before["flips"] + 1)
                self.assertEqual(data["pairs_found"], before["pairs_found"])
                self.assertEqual(data["open"], index)
            else:
                self.assertEqual(data["moves"], before["moves"] + 1)
                self.assertEqual(data["flips"], before["flips"] + 1)
                self.assertIsNone(data["open"])
                if before["cards"][before["open"]] == before["cards"][index]:
                    self.assertEqual(data["pairs_found"], before["pairs_found"] + 1)
                    self.assertIsNone(data["last_mismatch"])
                    self.assertEqual(turn.outcome, "puzzle_win" if data["pairs_found"] == TOTAL_PAIRS else "")
                else:
                    self.assertEqual(data["pairs_found"], before["pairs_found"])
                    self.assertIsNotNone(data["last_mismatch"])
                    self.assertEqual(turn.outcome, "")
            if turn.finished:
                self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["pairs_found"], TOTAL_PAIRS, "random play should finish within 300 steps")
        self.assertEqual(steps < 300, True)
        self.assertEqual(data["moves"], data["flips"] // 2)
        self.assert_invariants(data)
        self.assertTrue(all(data["matched"]))
        final = game.public(data)
        self.assertEqual(final["pairs_found"], 8)
        self.assertEqual(final["last_event"]["type"], "win")
        self.assertTrue(1 <= final["best_moves"] <= MAX_BEST_MOVES)
        self.assertEqual(final["best_moves"], data["moves"])


def last_pair(data):
    """Indices of the pair matched by the most recent win event, sorted."""
    return sorted(data["last_event"]["indices"])


if __name__ == "__main__":
    unittest.main()
