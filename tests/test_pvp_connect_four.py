"""Two-seat PvP behaviour for Connect Four (``data["pvp"] == True``).

Solo behaviour is covered by ``test_connect_four.py``; this module checks the
PvP contract: both seats move through ``advance`` according to ``data["next"]``
(human = seat 0 amber, ai = seat 1 moon-white), outcomes stay ``user_won`` /
``bot_won`` / ``draw`` from seat 0's perspective, and every private flag the
core injects survives play, hints, concede and rematches.
"""

import copy
import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astrbot_plugin_play_together.connect_four import ConnectFourGame, HEIGHT, WIDTH

# A complete 7x6 board with no four in a row for either side (21 stones each).
FULL_DRAW = [
    [1, 2, 2, 1, 1, 2, 2],
    [2, 1, 2, 1, 2, 1, 1],
    [1, 2, 1, 2, 1, 2, 1],
    [2, 2, 1, 2, 1, 2, 2],
    [1, 2, 1, 1, 2, 1, 2],
    [2, 1, 2, 2, 1, 1, 1],
]

SOLO_PUBLIC_KEYS = {
    "board", "next", "move_count", "legal_columns", "last_move", "winning_cells",
    "status", "recent_moves", "rules", "coordinates",
}
PVP_PUBLIC_KEYS = SOLO_PUBLIC_KEYS | {"pvp", "seat_names"}
SOLO_START_KEYS = {"board", "next", "moves", "winning_cells", "status"}

SEATS = ("阿明", "小月")  # seat 0 (amber, first), seat 1 (moon-white, second)


async def no_model(*args):
    raise AssertionError("PvP never asks a model or the local AI for a move")


def empty_board():
    return [[0] * WIDTH for _ in range(HEIGHT)]


def flipped(board):
    """Swap amber (1) and moon-white (2) stones on a copied board."""
    return [[({1: 2, 2: 1}.get(piece, 0)) for piece in row] for row in board]


class PvpConnectFourBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.game = ConnectFourGame()
        self.data = self.pvp_data()

    # ------------------------------------------------------------------ helpers
    def pvp_data(self, names=SEATS, board=None, next_turn="human"):
        data = self.game.start({}, random.Random(1))
        data["pvp"] = True
        data["seat_names"] = list(names)
        if board is not None:
            data["board"] = [row[:] for row in board]
            data["next"] = next_turn
            moves = []
            for col in range(WIDTH):
                for row in range(HEIGHT - 1, -1, -1):
                    piece = board[row][col]
                    if piece:
                        moves.append({"player": piece, "col": col, "row": row})
            data["moves"] = moves
        return data

    def solo_data(self, board=None, next_turn="human"):
        data = self.game.start({}, random.Random(1))
        if board is not None:
            data["board"] = [row[:] for row in board]
            data["next"] = next_turn
        return data

    def assert_pvp_flags(self, data, names=SEATS):
        self.assertIs(data.get("pvp"), True)
        self.assertEqual(data.get("seat_names"), list(names))

    def assert_board_gravity(self, board):
        for col in range(WIDTH):
            seen_empty = False
            for row in range(HEIGHT - 1, -1, -1):
                if board[row][col] == 0:
                    seen_empty = True
                else:
                    self.assertFalse(seen_empty, f"第 {col + 1} 列出现悬空棋子")

    def assert_neutral(self, text):
        """Facts for PvP must not use solo role-play wording."""
        for phrase in ("伙伴", "AI伙伴", "AI", "你赢了", "我赢了", "我先拿下", "你执"):
            self.assertNotIn(phrase, text)


class ConnectFourPvpContractTests(PvpConnectFourBase):
    def test_opening_and_instructions_are_neutral_for_both_seats(self):
        game, data = self.game, self.data
        opening = game.opening(data)
        self.assertFalse(opening.finished)
        # Deterministic neutral text: core need not ask a model to rewrite it.
        self.assertTrue(opening.generated)
        for phrase in ("双人四子棋", "阿明", "小月", "琥珀子", "先手", "月白子", "后手",
                       "7 列 6 行", "重力", "最低", "连成四子", "和棋"):
            self.assertIn(phrase, opening.facts)
        self.assert_neutral(opening.facts)

        instructions = game.instructions(data)
        for phrase in ("阿明", "小月", "轮流", "琥珀子", "先手", "月白子", "后手",
                       "7 列", "6 行", "四子", "和棋"):
            self.assertIn(phrase, instructions)
        for phrase in ("伙伴", "自动应手", "你执"):
            self.assertNotIn(phrase, instructions)

        # Missing or blank names fall back to neutral seat labels.
        nameless = self.pvp_data()
        nameless.pop("seat_names")
        self.assertIn("玩家 1", game.opening(nameless).facts)
        self.assertIn("玩家 2", game.opening(nameless).facts)
        self.assertEqual(game.public(nameless)["seat_names"], ["玩家 1", "玩家 2"])

        # Solo wording is untouched.
        solo = self.solo_data()
        solo_opening = game.opening(solo).facts
        self.assertIn("你执琥珀子先手", solo_opening)
        self.assertIn("我执月白子后手", solo_opening)
        self.assertFalse(game.opening(solo).generated)
        self.assertIn("伙伴", game.instructions(solo))
        self.assertNotIn("玩家 1", solo_opening)

    def test_public_includes_pvp_flags_without_leaking_or_mutating(self):
        game, data = self.game, self.data
        data["ai_debug"] = {"nodes": 12000, "search": "secret-minimax-tree"}
        data["secret_seed"] = 987654
        view = game.public(data)
        self.assertEqual(set(view), PVP_PUBLIC_KEYS)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], ["阿明", "小月"])
        self.assertEqual(view["legal_columns"], list(range(WIDTH)))
        self.assertEqual(view["rules"], game.instructions(data))
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["move_count"], 0)
        self.assertEqual(view["recent_moves"], [])
        serialized = json.dumps(view, ensure_ascii=False)
        for leaked in ("ai_debug", "secret_seed", "secret-minimax-tree", "nodes", "987654", "12000"):
            self.assertNotIn(leaked, serialized)
        self.assertIn("琥珀子", view["coordinates"])
        self.assertIn("月白子", view["coordinates"])
        self.assertNotIn("伙伴", view["coordinates"])
        self.assertNotIn("你", view["coordinates"])

        snapshot = copy.deepcopy(data)
        view["board"][0][0] = 99
        view["legal_columns"].append(9)
        view["winning_cells"].append([0, 0])
        view["seat_names"].append("旁观")
        view["recent_moves"].clear()
        self.assertEqual(data, snapshot)
        self.assertEqual(game.public(data, viewer="ai"), game.public(data, viewer="human"))

        # Solo public projection keeps its exact allowlist and wording.
        solo = self.solo_data()
        solo_view = game.public(solo)
        self.assertEqual(set(solo_view), SOLO_PUBLIC_KEYS)
        self.assertNotIn("pvp", solo_view)
        self.assertIn("你（琥珀子）", solo_view["coordinates"])

    def test_pvp_flags_survive_start_restart_and_play(self):
        game = self.game
        config = {"pvp": True, "seat_names": ["甲", "乙"]}
        started = game.start(config, random.Random(2))
        self.assertEqual(started["pvp"], True)
        self.assertEqual(started["seat_names"], ["甲", "乙"])
        self.assertEqual(started["board"], empty_board())
        self.assertEqual(started["next"], "human")
        self.assertEqual(started["status"], "playing")

        restarted = game.restart(config, random.Random(3), None)
        self.assertEqual(restarted["pvp"], True)
        self.assertEqual(restarted["seat_names"], ["甲", "乙"])

        # A rematch driven by ``previous_view`` also keeps the PvP metadata.
        previous_view = game.public(self.data)
        rematch = game.restart({}, random.Random(4), previous_view)
        self.assertEqual(rematch["pvp"], True)
        self.assertEqual(rematch["seat_names"], list(SEATS))
        self.assertEqual(rematch["board"], empty_board())
        self.assertEqual(rematch["moves"], [])
        self.assertEqual(rematch["status"], "playing")

        # Solo start/restart stay free of PvP metadata.
        solo = game.start({}, random.Random(5))
        self.assertEqual(set(solo), SOLO_START_KEYS)
        solo_restart = game.restart({}, random.Random(6), game.public(solo))
        self.assertEqual(set(solo_restart), SOLO_START_KEYS)

        # Flags and names survive every PvP state change.
        data = self.data
        game.advance(data, json.dumps({"col": 3}), random.Random(7))
        self.assert_pvp_flags(data)
        game.hint(data)
        self.assert_pvp_flags(data)
        game.advance(data, json.dumps({"col": 3}), random.Random(7))
        self.assert_pvp_flags(data)
        game.concede(data)
        self.assert_pvp_flags(data)
        public = game.public(data)
        self.assert_pvp_flags(public)
        self.assertEqual(data["next"], "human")
        self.assertEqual(public["status"], "bot_won")


class ConnectFourPvpPlayTests(PvpConnectFourBase):
    def test_both_seats_move_through_advance_alternating(self):
        game, data = self.game, self.data
        first = game.advance(data, json.dumps({"col": 3}), random.Random(1))
        self.assertIsNotNone(first)
        self.assertFalse(first.finished)
        self.assertTrue(first.generated)
        self.assertIn("阿明", first.facts)
        self.assertIn("小月", first.facts)
        self.assertIn("轮到小月", first.facts)
        self.assertIn("第 4 列", first.facts)
        self.assertIn("第 6 行", first.facts)
        self.assert_neutral(first.facts)
        self.assertEqual(data["board"][5][3], 1)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["moves"], [{"player": 1, "col": 3, "row": 5}])
        self.assertEqual(data["status"], "playing")
        self.assert_pvp_flags(data)
        self.assert_board_gravity(data["board"])

        view = game.public(data)
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["legal_columns"], list(range(WIDTH)))
        self.assertEqual(view["move_count"], 1)
        self.assertEqual(view["last_move"], {"player": 1, "col": 3, "row": 5})
        self.assertEqual(view["recent_moves"][-1]["player"], 1)
        self.assertEqual(view["recent_moves"][-1]["piece"], "琥珀子")

        # Seat 1's turn: the same ``advance`` path drops a moon-white stone.
        second = game.advance(data, json.dumps({"col": 3}), random.Random(1))
        self.assertIsNotNone(second)
        self.assertFalse(second.finished)
        self.assertTrue(second.generated)
        self.assertIn("小月", second.facts)
        self.assertIn("轮到阿明", second.facts)
        self.assertIn("第 5 行", second.facts)
        self.assert_neutral(second.facts)
        self.assertEqual(data["board"][4][3], 2)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["moves"][-1], {"player": 2, "col": 3, "row": 4})
        self.assertEqual(len(data["moves"]), 2)
        self.assert_pvp_flags(data)
        self.assert_board_gravity(data["board"])

        view = game.public(data)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["legal_columns"], list(range(WIDTH)))
        self.assertEqual(view["move_count"], 2)
        self.assertEqual(view["last_move"], {"player": 2, "col": 3, "row": 4})
        self.assertEqual(view["recent_moves"][-1]["player"], 2)
        self.assertEqual(view["recent_moves"][-1]["piece"], "月白子")

        # A dict payload works exactly like a JSON string for either side.
        third = game.advance(data, {"col": 4}, random.Random(1))
        self.assertFalse(third.finished)
        self.assertEqual(data["board"][5][4], 1)
        self.assertEqual(data["next"], "ai")
        fourth = game.advance(data, {"col": 4}, random.Random(1))
        self.assertFalse(fourth.finished)
        self.assertEqual(data["board"][4][4], 2)
        self.assertEqual(data["next"], "human")
        self.assertEqual([move["player"] for move in data["moves"]], [1, 2, 1, 2])

    def test_invalid_payloads_full_columns_and_unknown_next_do_not_change_state(self):
        game, data = self.game, self.data
        invalid = [
            "", "not json", "3", "[]", "null", '{"col": -1}', '{"col": 7}', '{"col": 99}',
            '{"col": "3"}', '{"col": 1.5}', '{"col": true}', '{"col": null}', "{}",
            '{"column": 3}',
        ]
        for text in invalid:
            with self.subTest(text=text, turn="human"):
                before = copy.deepcopy(data)
                turn = game.advance(data, text, random.Random(1))
                self.assertFalse(turn.finished)
                self.assertTrue(turn.generated)
                self.assertTrue(turn.facts)
                self.assert_neutral(turn.facts)
                self.assertEqual(data, before)

        # After the amber move it is seat 1's turn: bad payloads still change nothing.
        game.advance(data, json.dumps({"col": 2}), random.Random(1))
        waiting = copy.deepcopy(data)
        for text in invalid:
            with self.subTest(text=text, turn="ai"):
                turn = game.advance(data, text, random.Random(1))
                self.assertFalse(turn.finished)
                self.assertTrue(turn.generated)
                self.assertEqual(data, waiting)

        # A full column on either seat's turn is rejected without spending it.
        board = empty_board()
        for index, row in enumerate(range(HEIGHT - 1, -1, -1)):
            board[row][0] = 2 if index % 2 == 0 else 1
        for side in ("human", "ai"):
            with self.subTest(full="column 1", side=side):
                full = self.pvp_data(board=board, next_turn=side)
                before = copy.deepcopy(full)
                turn = game.advance(full, json.dumps({"col": 0}), random.Random(1))
                self.assertFalse(turn.finished)
                self.assertIn("满", turn.facts)
                self.assert_neutral(turn.facts)
                self.assertEqual(full, before)
                view = game.public(full)
                self.assertEqual(view["legal_columns"], [1, 2, 3, 4, 5, 6])
                self.assertEqual(view["legal_columns"], game.legal_columns(full["board"]))

        # An unexpected ``next`` marker is never treated as a playable side.
        odd = self.pvp_data()
        odd["next"] = "seat-0"
        before = copy.deepcopy(odd)
        turn = game.advance(odd, json.dumps({"col": 3}), random.Random(1))
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assert_neutral(turn.facts)
        self.assertEqual(odd, before)

    def test_seat0_wins_are_user_won_and_end_the_game(self):
        game = self.game
        board = empty_board()
        for col in range(3):
            board[5][col] = 1
        data = self.pvp_data(board=board, next_turn="human")
        before = copy.deepcopy(data)
        turn = game.advance(data, json.dumps({"col": 3}), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertTrue(turn.generated)
        self.assertIn("阿明", turn.facts)
        self.assertIn("四子连成一线", turn.facts)
        self.assertIn("拿下这局", turn.facts)
        self.assert_neutral(turn.facts)
        self.assertNotIn("你赢了", turn.facts)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], "ai")
        self.assertEqual({tuple(cell) for cell in data["winning_cells"]},
                         {(0, 5), (1, 5), (2, 5), (3, 5)})
        self.assertEqual(len(data["moves"]), len(before["moves"]) + 1)
        self.assert_pvp_flags(data)
        self.assertIsNone(game.ai_delay(data))

        view = game.public(data)
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["legal_columns"], [])
        self.assertEqual({tuple(cell) for cell in view["winning_cells"]},
                         {(0, 5), (1, 5), (2, 5), (3, 5)})
        self.assertEqual(len(view["recent_moves"]), 4)

        frozen = copy.deepcopy(data)
        later = game.advance(data, json.dumps({"col": 0}), random.Random(1))
        self.assertTrue(later.generated)
        self.assertEqual(data, frozen)

        # Full alternating game: seat 0 builds the bottom row, seat 1 answers elsewhere.
        live = self.pvp_data()
        for col in (0, 4, 1, 4, 2, 5, 3):
            turn = game.advance(live, json.dumps({"col": col}), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("阿明", turn.facts)
        self.assert_neutral(turn.facts)
        self.assertEqual(live["status"], "user_won")
        self.assertEqual(live["next"], "ai")
        self.assertEqual([move["player"] for move in live["moves"]], [1, 2, 1, 2, 1, 2, 1])
        self.assertEqual({tuple(cell) for cell in live["winning_cells"]},
                         {(0, 5), (1, 5), (2, 5), (3, 5)})
        self.assert_pvp_flags(live)

    def test_seat1_wins_are_bot_won_and_end_the_game(self):
        game = self.game
        board = empty_board()
        for col in (3, 4, 5):
            board[5][col] = 2
        data = self.pvp_data(board=board, next_turn="ai")
        before = copy.deepcopy(data)
        turn = game.advance(data, json.dumps({"col": 6}), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertTrue(turn.generated)
        self.assertIn("小月", turn.facts)
        self.assertIn("四子连成一线", turn.facts)
        self.assertIn("拿下这局", turn.facts)
        self.assert_neutral(turn.facts)
        self.assertNotIn("我先拿下", turn.facts)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "human")
        self.assertEqual({tuple(cell) for cell in data["winning_cells"]},
                         {(3, 5), (4, 5), (5, 5), (6, 5)})
        self.assertEqual(len(data["moves"]), len(before["moves"]) + 1)
        self.assert_pvp_flags(data)
        self.assertIsNone(game.ai_delay(data))

        view = game.public(data)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["legal_columns"], [])
        self.assertEqual(len(view["winning_cells"]), 4)

        frozen = copy.deepcopy(data)
        later = game.advance(data, json.dumps({"col": 0}), random.Random(1))
        self.assertTrue(later.generated)
        self.assertEqual(data, frozen)

        # Full alternating game: seat 1 builds the bottom row on their turns.
        live = self.pvp_data()
        for col in (0, 3, 0, 4, 1, 5, 1, 6):
            turn = game.advance(live, json.dumps({"col": col}), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("小月", turn.facts)
        self.assert_neutral(turn.facts)
        self.assertEqual(live["status"], "bot_won")
        self.assertEqual(live["next"], "human")
        self.assertEqual([move["player"] for move in live["moves"]],
                         [1, 2, 1, 2, 1, 2, 1, 2])
        self.assertEqual({tuple(cell) for cell in live["winning_cells"]},
                         {(3, 5), (4, 5), (5, 5), (6, 5)})
        self.assert_pvp_flags(live)

    def test_four_in_each_direction_wins_for_either_seat(self):
        horizontal = empty_board()
        for col in range(3):
            horizontal[5][col] = 1
        horizontal_win = (3, {(0, 5), (1, 5), (2, 5), (3, 5)})

        vertical = empty_board()
        for row in (3, 4, 5):
            vertical[row][0] = 1
        vertical_win = (0, {(0, 2), (0, 3), (0, 4), (0, 5)})

        down_right = empty_board()
        down_right[5][0] = 1
        down_right[5][1], down_right[4][1] = 2, 1
        down_right[5][2], down_right[4][2], down_right[3][2] = 2, 2, 1
        down_right[5][3], down_right[4][3], down_right[3][3] = 2, 2, 2
        down_right_win = (3, {(0, 5), (1, 4), (2, 3), (3, 2)})

        up_right = empty_board()
        up_right[2][0], up_right[3][0], up_right[4][0], up_right[5][0] = 1, 2, 2, 2
        up_right[3][1], up_right[4][1], up_right[5][1] = 1, 2, 2
        up_right[4][2], up_right[5][2] = 1, 2
        up_right_win = (3, {(0, 2), (1, 3), (2, 4), (3, 5)})

        cases = [
            ("horizontal", horizontal, *horizontal_win),
            ("vertical", vertical, *vertical_win),
            ("down-right", down_right, *down_right_win),
            ("up-right", up_right, *up_right_win),
        ]
        for name, base, col, expected in cases:
            for player, next_turn, outcome, next_after in (
                (1, "human", "user_won", "ai"),
                (2, "ai", "bot_won", "human"),
            ):
                with self.subTest(direction=name, player=player):
                    board = base if player == 1 else flipped(base)
                    data = self.pvp_data(board=board, next_turn=next_turn)
                    before = copy.deepcopy(data)
                    turn = self.game.advance(data, json.dumps({"col": col}), random.Random(1))
                    self.assertTrue(turn.finished)
                    self.assertEqual(turn.outcome, outcome)
                    self.assertTrue(turn.generated)
                    self.assert_neutral(turn.facts)
                    winner_name = "阿明" if player == 1 else "小月"
                    self.assertIn(winner_name, turn.facts)
                    self.assertIn("四子连成一线", turn.facts)
                    self.assertEqual(data["status"], outcome)
                    self.assertEqual(data["next"], next_after)
                    self.assertEqual({tuple(cell) for cell in data["winning_cells"]}, expected)
                    self.assertEqual(len(data["moves"]), len(before["moves"]) + 1)
                    self.assertIn(col, self.game.legal_columns(before["board"]))
                    self.assert_pvp_flags(data)
                    self.assertIsNone(self.game.ai_delay(data))

    def test_full_board_without_four_is_a_draw_for_pvp(self):
        game = self.game
        board = [row[:] for row in FULL_DRAW]
        # Leave the top cells of columns 0 and 1 open: amber fills col 0, then
        # moon-white fills col 1 for the 42nd stone.  FULL_DRAW[0][0] is amber
        # and FULL_DRAW[0][1] is moon-white, matching whose turn it is.
        self.assertEqual(board[0][0], 1)
        self.assertEqual(board[0][1], 2)
        board[0][0] = 0
        board[0][1] = 0
        data = self.pvp_data(board=board, next_turn="human")
        self.assertEqual(len(data["moves"]), 40)
        self.assertEqual(game.public(data)["legal_columns"], [0, 1])
        self.assertEqual(set(game.public(data)) & {"pvp", "seat_names"}, {"pvp", "seat_names"})

        turn = game.advance(data, json.dumps({"col": 0}), random.Random(1))
        self.assertIsNotNone(turn)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assert_neutral(turn.facts)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["board"][0][0], 1)
        self.assertEqual(game.public(data)["legal_columns"], [1])
        self.assertEqual(sum(1 for row in data["board"] for cell in row if cell), 41)

        turn = game.advance(data, json.dumps({"col": 1}), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertTrue(turn.generated)
        self.assertIn("和棋", turn.facts)
        self.assert_neutral(turn.facts)
        self.assertEqual(data["board"], FULL_DRAW)
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["winning_cells"], [])
        self.assert_pvp_flags(data)
        self.assertIsNone(game.ai_delay(data))

        view = game.public(data)
        self.assertEqual(view["status"], "draw")
        self.assertEqual(view["legal_columns"], [])
        self.assertEqual(view["move_count"], 42)
        self.assertEqual(len(view["recent_moves"]), 6)
        frozen = copy.deepcopy(data)
        later = game.advance(data, json.dumps({"col": 0}), random.Random(1))
        self.assertTrue(later.generated)
        self.assertEqual(data, frozen)

        details = game.scene_details(view)
        self.assertEqual(details["status"], "draw")
        self.assertIn("和棋", details["summary"])
        self.assertNotIn("winning_line", details)
        self.assertNotIn("AI伙伴", details["summary"])
        self.assertNotIn("用户", details["summary"])
        self.assertEqual(game.scene_details({"pvp": True, "status": "draw", "move_count": 42})["status"], "draw")


class ConnectFourPvpTurnActionTests(PvpConnectFourBase):
    def test_concede_from_either_seat_and_finished_results_never_overwrite(self):
        game = self.game

        # Seat 0 is to move and forfeits -> seat 1 (moon-white) wins (bot_won).
        data = self.pvp_data()
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("阿明认输了", turn.facts)
        self.assertIn("小月拿下", turn.facts)
        self.assertIn("棋盘还没落子", turn.facts)
        self.assert_neutral(turn.facts)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["winning_cells"], [])
        self.assertEqual(data["moves"], [])
        self.assert_pvp_flags(data)
        view = game.public(data)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["legal_columns"], [])
        self.assertIsNone(game.ai_delay(data))

        frozen = copy.deepcopy(data)
        again = game.concede(data)
        self.assertTrue(again.finished)
        self.assertEqual(again.outcome, "bot_won")
        self.assert_neutral(again.facts)
        self.assertEqual(data, frozen)
        late = game.advance(data, json.dumps({"col": 0}), random.Random(1))
        self.assertTrue(late.generated)
        self.assertEqual(data, frozen)

        # Seat 1 is to move and forfeits -> seat 0 (amber) wins (user_won).
        data = self.pvp_data()
        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        self.assertEqual(data["next"], "ai")
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("小月认输了", turn.facts)
        self.assertIn("阿明拿下", turn.facts)
        self.assertIn("1 手", turn.facts)
        self.assert_neutral(turn.facts)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["winning_cells"], [])
        self.assertEqual(len(data["moves"]), 1)
        self.assert_pvp_flags(data)
        self.assertEqual(game.public(data)["status"], "user_won")
        self.assertEqual(game.public(data)["legal_columns"], [])
        self.assertIsNone(game.ai_delay(data))

        # Already finished by a four: concede must not flip the winner.
        board = empty_board()
        for col in (3, 4, 5):
            board[5][col] = 2
        won = self.pvp_data(board=board, next_turn="ai")
        game.advance(won, json.dumps({"col": 6}), random.Random(1))
        self.assertEqual(won["status"], "bot_won")
        frozen = copy.deepcopy(won)
        turn = game.concede(won)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assert_neutral(turn.facts)
        self.assertEqual(won, frozen)
        self.assertEqual(won["status"], "bot_won")
        self.assertEqual(len(won["winning_cells"]), 4)

        # Already drawn: concede keeps the draw result as well.
        draw_board = [row[:] for row in FULL_DRAW]
        draw_board[0][0] = 0
        draw_board[0][1] = 0
        drawn = self.pvp_data(board=draw_board, next_turn="human")
        game.advance(drawn, json.dumps({"col": 0}), random.Random(1))
        game.advance(drawn, json.dumps({"col": 1}), random.Random(1))
        self.assertEqual(drawn["status"], "draw")
        frozen = copy.deepcopy(drawn)
        turn = game.concede(drawn)
        self.assertEqual(turn.outcome, "draw")
        self.assertEqual(drawn, frozen)

        # Solo concede still means "stopped", not a PvP forfeit win.
        solo = self.solo_data()
        turn = game.concede(solo)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(solo["status"], "stopped")
        self.assertIn("收在这里", turn.facts)
        self.assertNotIn("pvp", solo)

    async def test_pvp_ai_delay_is_none_and_ai_turn_is_harmless(self):
        game, data = self.game, self.data
        self.assertIsNone(game.ai_delay(data))  # seat 0's turn
        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        self.assertEqual(data["next"], "ai")
        self.assertIsNone(game.ai_delay(data))  # seat 1's turn: no AI job ever
        before = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertIsInstance(turn.facts, str)
        self.assertTrue(turn.facts)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assert_neutral(turn.facts)
        self.assertEqual(data, before)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["status"], "playing")
        self.assertEqual(len(data["moves"]), 1)
        self.assert_pvp_flags(data)

        # On seat 0's turn the guard is equally inert.
        data = self.pvp_data()
        before = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)

        # Finished PvP rooms are inert too, never overwriting their result.
        won = self.pvp_data()
        game.concede(won)
        frozen = copy.deepcopy(won)
        turn = await game.ai_turn(won, random.Random(1), no_model)
        self.assertTrue(turn.generated)
        self.assertEqual(won, frozen)
        self.assertEqual(won["status"], "bot_won")

        # Solo AI delay/ai_turn remain unchanged.
        solo = self.solo_data()
        game.advance(solo, json.dumps({"col": 3}), random.Random(1))
        self.assertEqual(game.ai_delay(solo), game.AI_DELAY)
        solo_turn = await game.ai_turn(solo, random.Random(1), no_model)
        self.assertTrue(solo_turn.generated)
        self.assertEqual(solo["next"], "human")

    def test_pvp_hint_for_either_side_never_mutates_state(self):
        game, data = self.game, self.data
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn("列", turn.facts)
        self.assert_neutral(turn.facts)
        self.assertEqual(data, before)
        suggestion = int(turn.facts.split("第 ")[1].split(" 列")[0]) - 1
        self.assertIn(suggestion, game.legal_columns(data["board"]))

        # Seat 1's turn: the hint is computed for seat 1 and still changes nothing.
        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        waiting = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn("列", turn.facts)
        self.assert_neutral(turn.facts)
        self.assertEqual(data, waiting)
        suggestion = int(turn.facts.split("第 ")[1].split(" 列")[0]) - 1
        self.assertIn(suggestion, game.legal_columns(data["board"]))

        # Each side is told about its own immediate four (seat 0: amber, seat 1: moon-white).
        amber_board = empty_board()
        for col in (0, 1, 2):
            amber_board[5][col] = 1
        amber = self.pvp_data(board=amber_board, next_turn="human")
        before = copy.deepcopy(amber)
        turn = game.hint(amber)
        self.assertIn("第 4 列", turn.facts)
        self.assertIn("连成四子", turn.facts)
        self.assert_neutral(turn.facts)
        self.assertEqual(amber, before)

        moon_board = empty_board()
        for col in (0, 1, 2):
            moon_board[5][col] = 2
        moon = self.pvp_data(board=moon_board, next_turn="ai")
        before = copy.deepcopy(moon)
        turn = game.hint(moon)
        self.assertIn("第 4 列", turn.facts)
        self.assertIn("连成四子", turn.facts)
        self.assert_neutral(turn.facts)
        self.assertEqual(moon, before)

        # Hint after the game ended, and on a full board, is harmless and neutral.
        finished = self.pvp_data()
        game.concede(finished)
        frozen = copy.deepcopy(finished)
        turn = game.hint(finished)
        self.assertTrue(turn.generated)
        self.assert_neutral(turn.facts)
        self.assertEqual(finished, frozen)

        full_board = [row[:] for row in FULL_DRAW]
        full = self.pvp_data(board=full_board, next_turn="human")
        before = copy.deepcopy(full)
        turn = game.hint(full)
        self.assertTrue(turn.generated)
        self.assert_neutral(turn.facts)
        self.assertEqual(full, before)

        # Solo hint still addresses the user and waits for the AI side.
        solo = self.solo_data()
        self.assertIn("伙伴", game.hint(solo).facts)
        game.advance(solo, json.dumps({"col": 3}), random.Random(1))
        self.assertIn("等我把这一手落好", game.hint(solo).facts)


class ConnectFourPvpProjectionTests(PvpConnectFourBase):
    def test_describe_action_names_the_moving_seat_for_both_sides(self):
        game, data = self.game, self.data
        first = game.describe_action(data, json.dumps({"col": 3}))
        self.assertIn("阿明", first)
        self.assertIn("琥珀子", first)
        self.assertIn("第 4 列", first)
        self.assertIn("第 6 行", first)
        self.assertNotIn("伙伴", first)
        self.assertNotIn("你", first)

        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        second = game.describe_action(data, json.dumps({"col": 3}))
        self.assertIn("小月", second)
        self.assertIn("月白子", second)
        self.assertIn("第 4 列", second)
        self.assertIn("第 5 行", second)
        self.assertNotIn("伙伴", second)
        self.assertNotIn("你", second)

        # Full columns and malformed payloads stay sensible and never raise.
        board = empty_board()
        for row in range(HEIGHT):
            board[row][0] = 1
        full = self.pvp_data(board=board, next_turn="ai")
        message = game.describe_action(full, json.dumps({"col": 0}))
        self.assertIn("小月", message)
        self.assertIn("满", message)
        self.assertNotIn("伙伴", message)
        for text in ("not json", "{}", '{"col": 7}', '{"col": -1}', "3", ""):
            message = game.describe_action(data, text)
            self.assertIsInstance(message, str)
            self.assertTrue(message)

        # Solo wording is untouched.
        solo = self.solo_data()
        solo_message = game.describe_action(solo, json.dumps({"col": 3}))
        self.assertEqual(solo_message, "在第 4 列落子，棋子落在第 6 行")

    def test_recent_moves_and_scene_details_use_seat_names_for_pvp(self):
        game, data = self.game, self.data
        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        view = game.public(data)
        details = game.scene_details(view)
        self.assertEqual(details["status"], "playing")
        self.assertEqual(details["next"], "ai")
        self.assertIn("小月", details["summary"])
        self.assertIn("轮到小月落子", details["summary"])
        self.assertNotIn("用户", details["summary"])
        self.assertNotIn("AI伙伴", details["summary"])
        self.assertEqual([move["actor"] for move in details["recent_moves"]], ["human"])
        self.assertEqual(details["last_move"]["piece"], "琥珀子")
        self.assertNotIn("winning_line", details)

        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        view = game.public(data)
        details = game.scene_details(view)
        self.assertEqual(details["next"], "human")
        self.assertIn("轮到阿明落子", details["summary"])
        self.assertEqual([move["actor"] for move in details["recent_moves"]], ["human", "ai"])
        self.assertEqual([move["piece"] for move in details["recent_moves"]], ["琥珀子", "月白子"])
        self.assertEqual(details["last_move"]["actor"], "ai")
        self.assertNotIn("用户", details["summary"])
        self.assertNotIn("AI伙伴", details["summary"])

        # Seat 0 win summary names the amber seat and keeps the winning line.
        amber_board = empty_board()
        for col in (0, 1, 2):
            amber_board[5][col] = 1
        amber = self.pvp_data(board=amber_board, next_turn="human")
        game.advance(amber, json.dumps({"col": 3}), random.Random(1))
        details = game.scene_details(game.public(amber))
        self.assertEqual(details["status"], "user_won")
        self.assertIn("阿明", details["summary"])
        self.assertIn("琥珀子", details["summary"])
        self.assertIn("赢下这局", details["summary"])
        self.assertNotIn("用户", details["summary"])
        self.assertNotIn("AI伙伴", details["summary"])
        self.assertEqual(len(details["winning_line"]), 4)

        # Seat 1 win summary names the moon-white seat.
        moon_board = empty_board()
        for col in (3, 4, 5):
            moon_board[5][col] = 2
        moon = self.pvp_data(board=moon_board, next_turn="ai")
        game.advance(moon, json.dumps({"col": 6}), random.Random(1))
        details = game.scene_details(game.public(moon))
        self.assertEqual(details["status"], "bot_won")
        self.assertIn("小月", details["summary"])
        self.assertIn("月白子", details["summary"])
        self.assertIn("赢下这局", details["summary"])
        self.assertNotIn("用户", details["summary"])
        self.assertNotIn("AI伙伴", details["summary"])

        # Forfeits have no four: the summary stays neutral and has no winning line.
        forfeited = self.pvp_data()
        game.concede(forfeited)
        details = game.scene_details(game.public(forfeited))
        self.assertEqual(details["status"], "bot_won")
        self.assertIn("小月", details["summary"])
        self.assertIn("赢下这局", details["summary"])
        self.assertNotIn("连成四子", details["summary"])
        self.assertNotIn("winning_line", details)


if __name__ == "__main__":
    unittest.main()
