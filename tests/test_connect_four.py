"""Connect Four rules, public projection and local alpha-beta AI."""

import asyncio
import copy
import json
import random
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astrbot_plugin_play_together.connect_four import ConnectFourGame, HEIGHT, WIDTH
from astrbot_plugin_play_together.game_api import BOARD_GAMES, Game

# A complete 7x6 board with no four in a row for either side (21 stones each).
FULL_DRAW = [
    [1, 2, 2, 1, 1, 2, 2],
    [2, 1, 2, 1, 2, 1, 1],
    [1, 2, 1, 2, 1, 2, 1],
    [2, 2, 1, 2, 1, 2, 2],
    [1, 2, 1, 1, 2, 1, 2],
    [2, 1, 2, 2, 1, 1, 1],
]

PUBLIC_KEYS = {
    "board", "next", "move_count", "legal_columns", "last_move", "winning_cells",
    "status", "recent_moves", "rules", "coordinates",
}


async def no_model(*args):
    raise AssertionError("四子棋的 AI 必须本地决策，不能请求模型")


def empty_board():
    return [[0] * WIDTH for _ in range(HEIGHT)]


class ConnectFourBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.game = ConnectFourGame()
        self.data = self.game.start({}, random.Random(1))

    # ------------------------------------------------------------------ helpers
    def configured(self, board, next_turn="human", fill_moves=True):
        data = self.game.start({}, random.Random(2))
        data["board"] = [row[:] for row in board]
        data["next"] = next_turn
        if fill_moves:
            moves = []
            for col in range(WIDTH):
                for row in range(HEIGHT - 1, -1, -1):
                    piece = board[row][col]
                    if piece:
                        moves.append({"player": piece, "col": col, "row": row})
            data["moves"] = moves
        return data

    def immediate_wins(self, board, player):
        """Columns where ``player`` would win right now (board is restored)."""
        result = []
        for col in self.game.legal_columns(board):
            row = self.game.landing_row(board, col)
            board[row][col] = player
            if self.game.winning_cells(board, col, row, player):
                result.append(col)
            board[row][col] = 0
        return result

    def assert_board_gravity(self, board):
        for col in range(WIDTH):
            seen_empty = False
            for row in range(HEIGHT - 1, -1, -1):
                if board[row][col] == 0:
                    seen_empty = True
                else:
                    self.assertFalse(seen_empty, f"第 {col + 1} 列出现悬空棋子")

    def human_stone(self, board, row, col):
        board[row][col] = 1

    def ai_stone(self, board, row, col):
        board[row][col] = 2


class ConnectFourContractTests(ConnectFourBase):
    def test_contract_metadata_controls_and_opening(self):
        game = self.game
        self.assertIsInstance(game, Game)
        self.assertEqual(game.category, BOARD_GAMES)
        self.assertEqual(game.name, "四子棋")
        self.assertEqual(game.web_script, "games/connect-four.js")
        self.assertEqual(len(game.icon), 1)
        required = {"四子棋", "四连棋", "连四", "connect four", "connect4"}
        self.assertTrue(required.issubset(game.aliases))
        self.assertTrue(game.companion_speech)
        self.assertEqual(game.controls(self.data), {
            "type": "custom", "again_label": "再来一局", "concede_label": "结束本局",
        })
        instructions = game.instructions(self.data)
        for phrase in ("7 列", "6 行", "四子", "和棋"):
            self.assertIn(phrase, instructions)
        opening = game.opening(self.data)
        self.assertFalse(opening.finished)
        for phrase in ("琥珀子", "先手", "月白子", "后手", "7 列 6 行", "重力", "最低", "连成四子", "和棋"):
            self.assertIn(phrase, opening.facts)
        self.assertGreaterEqual(len(game.quick_messages), 2)
        for pair in game.quick_messages:
            self.assertEqual(len(pair), 2)
            self.assertTrue(all(isinstance(item, str) and item.strip() for item in pair))

    def test_start_state_and_public_allowlist(self):
        game, data = self.game, self.data
        self.assertEqual(data["board"], empty_board())
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["moves"], [])
        self.assertEqual(data["winning_cells"], [])

        view = game.public(data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertEqual(view["board"], empty_board())
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["move_count"], 0)
        self.assertEqual(view["legal_columns"], list(range(WIDTH)))
        self.assertIsNone(view["last_move"])
        self.assertEqual(view["winning_cells"], [])
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["recent_moves"], [])
        self.assertEqual(view["rules"], game.instructions(data))
        self.assertEqual(len(view["board"]), 6)
        self.assertTrue(all(len(row) == 7 for row in view["board"]))

    def test_public_never_leaks_private_state_and_returns_copies(self):
        game, data = self.game, self.data
        data["ai_debug"] = {"nodes": 12000, "search": "secret-minimax-tree", "rng": 12345}
        data["secret_seed"] = 987654
        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        view = game.public(data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        serialized = json.dumps(view, ensure_ascii=False)
        for leaked in ("ai_debug", "secret_seed", "secret-minimax-tree", "nodes", "987654", "12000"):
            self.assertNotIn(leaked, serialized)
        self.assertEqual(set(view["last_move"]), {"player", "col", "row"})
        self.assertEqual(view["last_move"], {"player": 1, "col": 3, "row": 5})
        self.assertIn(view["next"], ("human", "ai"))
        self.assertEqual(view["legal_columns"], [])
        self.assertEqual(view["move_count"], 1)
        for move in view["recent_moves"]:
            self.assertNotIn("nodes", move)
            self.assertNotIn("score", move)

        snapshot = copy.deepcopy(data)
        view["board"][0][0] = 99
        view["winning_cells"].append([0, 0])
        view["legal_columns"].append(9)
        view["recent_moves"].clear()
        view["last_move"]["col"] = 0
        self.assertEqual(data, snapshot)
        self.assertEqual(game.public(data, viewer="ai"), game.public(data, viewer="human"))

    def test_restart_returns_fresh_independent_state(self):
        game, data = self.game, self.data
        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        data["board"][2][3] = 1  # a little dirt that must not survive a restart
        previous_view = game.public(data)
        fresh = game.restart({}, random.Random(9), previous_view)
        self.assertEqual(fresh["board"], empty_board())
        self.assertEqual(fresh["next"], "human")
        self.assertEqual(fresh["moves"], [])
        self.assertEqual(fresh["winning_cells"], [])
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(game.public(fresh)["move_count"], 0)
        # The new board is independent from the old room and from the old view.
        fresh["board"][5][0] = 1
        fresh["moves"].append({"player": 1, "col": 0, "row": 5})
        self.assertEqual(data["board"][5][0], 0)
        self.assertEqual(previous_view["board"][5][0], 0)
        self.assertEqual(game.restart({}, random.Random(3), None)["board"], empty_board())


class ConnectFourRuleTests(ConnectFourBase):
    async def test_gravity_drops_to_the_lowest_empty_row(self):
        game, data = self.game, self.data
        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        self.assertEqual(data["board"][5][3], 1)
        self.assertEqual(data["next"], "ai")
        await game.ai_turn(data, random.Random(1), no_model)
        self.assertEqual(data["next"], "human")
        expected_row = game.landing_row(data["board"], 3)
        self.assertIsNotNone(expected_row)
        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        self.assertEqual(data["board"][expected_row][3], 1)
        for row in range(expected_row + 1, HEIGHT):
            self.assertNotEqual(data["board"][row][3], 0)
        self.assert_board_gravity(data["board"])
        self.assertEqual(game.public(data)["move_count"], 3)
        self.assertEqual(game.public(data)["last_move"], {"player": 1, "col": 3, "row": expected_row})

    async def test_gravity_reaches_bottom_of_edges_and_stacks(self):
        game = self.game
        data = self.configured(empty_board(), "human")
        await self._forced_human(data, 0)
        await self._forced_human(data, 6)
        await self._forced_human(data, 0)
        self.assertEqual(data["board"][5][0], 1)
        self.assertEqual(data["board"][4][0], 1)
        self.assertEqual(data["board"][5][6], 1)
        self.assert_board_gravity(data["board"])

    async def _forced_human(self, data, col):
        """Let the human drop into ``col`` and then let the AI answer."""
        self.assertEqual(data["next"], "human")
        turn = self.game.advance(data, json.dumps({"col": col}), random.Random(3))
        self.assertIsNotNone(turn)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(data["next"], "ai")
        await self.game.ai_turn(data, random.Random(3), no_model)
        if data["status"] == "playing":
            self.assertEqual(data["next"], "human")

    def test_invalid_column_payloads_do_not_change_state(self):
        game, data = self.game, self.data
        invalid = [
            "", "not json", "3", "[]", "null", '{"col": -1}', '{"col": 7}', '{"col": 99}',
            '{"col": "3"}', '{"col": 1.5}', '{"col": 1.0}', '{"col": true}', '{"col": false}',
            '{"col": null}', '{"col": [3]}', '{"column": 3}', "{}",
        ]
        for text in invalid:
            with self.subTest(text=text):
                before = copy.deepcopy(data)
                turn = game.advance(data, text, random.Random(1))
                self.assertFalse(turn.finished)
                self.assertTrue(turn.generated)
                self.assertTrue(turn.facts)
                self.assertEqual(data, before)
        self.assertEqual(game.public(data)["move_count"], 0)
        self.assertEqual(game.public(data)["legal_columns"], list(range(WIDTH)))

    def test_out_of_turn_and_full_column_do_not_spend_a_turn(self):
        game, data = self.game, self.data
        game.advance(data, json.dumps({"col": 2}), random.Random(1))
        after_human = copy.deepcopy(data)
        turn = game.advance(data, json.dumps({"col": 3}), random.Random(1))
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(data, after_human)

        # Fill column 0 with a non-winning alternating stack and try again.
        board = empty_board()
        for index, row in enumerate(range(HEIGHT - 1, -1, -1)):
            board[row][0] = 2 if index % 2 == 0 else 1
        data = self.configured(board, "human")
        before = copy.deepcopy(data)
        turn = game.advance(data, json.dumps({"col": 0}), random.Random(1))
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn("满", turn.facts)
        self.assertEqual(data, before)
        view = game.public(data)
        self.assertEqual(view["legal_columns"], [1, 2, 3, 4, 5, 6])
        self.assertEqual(view["last_move"], {"player": 1, "col": 0, "row": 0})

    def test_win_in_each_direction(self):
        cases = []

        horizontal = empty_board()
        for col in range(3):
            horizontal[5][col] = 1
        cases.append(("horizontal", horizontal, 3, {(0, 5), (1, 5), (2, 5), (3, 5)}))

        vertical = empty_board()
        for row in (3, 4, 5):
            vertical[row][0] = 1
        cases.append(("vertical", vertical, 0, {(0, 2), (0, 3), (0, 4), (0, 5)}))

        down_right = empty_board()
        down_right[5][0] = 1
        down_right[5][1], down_right[4][1] = 2, 1
        down_right[5][2], down_right[4][2], down_right[3][2] = 2, 2, 1
        down_right[5][3], down_right[4][3], down_right[3][3] = 2, 2, 2
        cases.append(("down-right", down_right, 3, {(0, 5), (1, 4), (2, 3), (3, 2)}))

        up_right = empty_board()
        up_right[2][0], up_right[3][0], up_right[4][0], up_right[5][0] = 1, 2, 2, 2
        up_right[3][1], up_right[4][1], up_right[5][1] = 1, 2, 2
        up_right[4][2], up_right[5][2] = 1, 2
        cases.append(("up-right", up_right, 3, {(0, 2), (1, 3), (2, 4), (3, 5)}))

        edge = empty_board()
        for col in (3, 4, 5):
            edge[5][col] = 1
        cases.append(("right-edge", edge, 6, {(3, 5), (4, 5), (5, 5), (6, 5)}))

        for name, board, col, expected in cases:
            with self.subTest(direction=name):
                data = self.configured(board, "human")
                before = copy.deepcopy(data)
                turn = self.game.advance(data, json.dumps({"col": col}), random.Random(1))
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "user_won")
                self.assertTrue(turn.generated)
                self.assertEqual(turn.feeling, "impressed")
                self.assertIn("你赢了", turn.facts)
                self.assertEqual(data["status"], "user_won")
                self.assertEqual({tuple(cell) for cell in data["winning_cells"]}, expected)
                self.assertEqual(len(data["winning_cells"]), 4)
                self.assertEqual(len(data["moves"]), len(before["moves"]) + 1)
                view = self.game.public(data)
                self.assertEqual({tuple(cell) for cell in view["winning_cells"]}, expected)
                self.assertEqual(view["status"], "user_won")
                self.assertEqual(view["legal_columns"], [])
                self.assertIsNone(self.game.ai_delay(data))
                self.assertIn(view["next"], ("human", "ai"))
                # A finished game accepts no further stones.
                frozen = copy.deepcopy(data)
                later = self.game.advance(data, json.dumps({"col": 0}), random.Random(1))
                self.assertTrue(later.generated)
                self.assertEqual(data, frozen)

    def test_overlapping_four_and_long_runs_still_win(self):
        # Five in a row: the new stone at column 2 completes overlapping fours.
        board = empty_board()
        for col in (0, 1, 3, 4):
            board[5][col] = 1
        data = self.configured(board, "human")
        turn = self.game.advance(data, json.dumps({"col": 2}), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(len(data["winning_cells"]), 4)
        self.assertIn([2, 5], data["winning_cells"])
        self.assertTrue(all(row == 5 for _, row in data["winning_cells"]))
        self.assertEqual(sorted(col for col, _ in data["winning_cells"]), [1, 2, 3, 4])

        # One drop completes both a horizontal four and a diagonal four.
        board = empty_board()
        board[2][0], board[3][0], board[4][0], board[5][0] = 1, 2, 2, 1
        board[3][1], board[4][1], board[5][1] = 1, 2, 1
        board[4][2], board[5][2] = 1, 1
        data = self.configured(board, "human")
        turn = self.game.advance(data, json.dumps({"col": 3}), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        expected = {(0, 5), (1, 5), (2, 5), (3, 5), (0, 2), (1, 3), (2, 4)}
        self.assertEqual({tuple(cell) for cell in data["winning_cells"]}, expected)
        self.assertEqual(len(data["winning_cells"]), 7)
        self.assertEqual(self.game.winning_cells(data["board"], 3, 5, 1), data["winning_cells"])

    async def test_full_board_without_four_is_a_draw(self):
        game = self.game
        board = [row[:] for row in FULL_DRAW]
        # Leave the top cells of columns 0 and 1 open so the last two stones
        # (human, then AI) fill an otherwise complete drawn board.
        board[0][0] = 0
        board[0][1] = 0
        data = self.configured(board, "human")
        self.assertEqual(len(data["moves"]), 40)
        self.assertEqual(game.public(data)["legal_columns"], [0, 1])

        turn = game.advance(data, json.dumps({"col": 0}), random.Random(1))
        self.assertIsNotNone(turn)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(game.public(data)["legal_columns"], [])
        self.assertEqual(sum(1 for row in data["board"] for cell in row if cell), 41)

        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertTrue(turn.generated)
        self.assertIn("和棋", turn.facts)
        self.assertEqual(data["board"], FULL_DRAW)
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["winning_cells"], [])
        view = game.public(data)
        self.assertEqual(view["move_count"], 42)
        self.assertEqual(view["status"], "draw")
        self.assertEqual(view["legal_columns"], [])
        self.assertEqual(len(view["recent_moves"]), 6)
        self.assertIsNone(game.ai_delay(data))
        self.assertIn(view["next"], ("human", "ai"))
        frozen = copy.deepcopy(data)
        game.advance(data, json.dumps({"col": 0}), random.Random(1))
        self.assertEqual(data, frozen)
        details = game.scene_details(view)
        self.assertEqual(details["status"], "draw")
        self.assertIn("和棋", details["summary"])
        self.assertNotIn("winning_line", details)


class ConnectFourAITests(ConnectFourBase):
    async def test_ai_takes_an_immediate_win_in_each_direction(self):
        # Horizontal: AI has bottom stones in columns 0, 1, 2.
        board = empty_board()
        for col in range(3):
            board[5][col] = 2
        data = self.configured(board, "ai")
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertTrue(turn.generated)
        self.assertIn("我", turn.facts)
        self.assertEqual(data["moves"][-1], {"player": 2, "col": 3, "row": 5})
        self.assertEqual({tuple(cell) for cell in data["winning_cells"]}, {(0, 5), (1, 5), (2, 5), (3, 5)})
        self.assertEqual(self.game.public(data)["status"], "bot_won")
        self.assertIsNone(self.game.ai_delay(data))

        # Vertical: AI has three stacked in column 6.
        board = empty_board()
        for row in (3, 4, 5):
            board[row][6] = 2
        data = self.configured(board, "ai")
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["moves"][-1], {"player": 2, "col": 6, "row": 2})
        self.assertEqual({tuple(cell) for cell in data["winning_cells"]}, {(6, 2), (6, 3), (6, 4), (6, 5)})

        # Diagonal up-right: AI at (0,2), (1,3), (2,4); dropping in column 3 wins at (3,5).
        board = empty_board()
        board[2][0], board[3][0], board[4][0], board[5][0] = 2, 1, 1, 2
        board[3][1], board[4][1], board[5][1] = 2, 1, 1
        board[4][2], board[5][2] = 2, 1
        data = self.configured(board, "ai")
        self.assertEqual(self.immediate_wins([row[:] for row in board], 1), [])
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["moves"][-1], {"player": 2, "col": 3, "row": 5})
        self.assertEqual({tuple(cell) for cell in data["winning_cells"]}, {(0, 2), (1, 3), (2, 4), (3, 5)})

        # Two winning columns: the AI only needs one of them.
        board = empty_board()
        for col in (3, 4, 5):
            board[5][col] = 2
        data = self.configured(board, "ai")
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn(data["moves"][-1]["col"], (2, 6))

    async def test_ai_wins_instead_of_blocking_when_both_are_available(self):
        board = empty_board()
        for col in range(3):
            board[5][col] = 1  # human threatens column 3
        for row in (3, 4, 5):
            board[row][6] = 2  # AI wins immediately in column 6
        data = self.configured(board, "ai")
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["moves"][-1], {"player": 2, "col": 6, "row": 2})

    async def test_ai_blocks_immediate_human_wins(self):
        # Horizontal: human bottom stones in columns 0, 1, 2 -> block column 3.
        board = empty_board()
        for col in range(3):
            board[5][col] = 1
        data = self.configured(board, "ai")
        before = copy.deepcopy(board)
        self.assertEqual(self.immediate_wins(before, 1), [3])
        self.assertEqual(self.immediate_wins(before, 2), [])
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(data["moves"][-1], {"player": 2, "col": 3, "row": 5})
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["status"], "playing")
        self.assertEqual(self.immediate_wins([row[:] for row in data["board"]], 1), [])

        # Vertical: human stacked in column 1 -> block column 1 on top.
        board = empty_board()
        for row in (3, 4, 5):
            board[row][1] = 1
        data = self.configured(board, "ai")
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertEqual(data["moves"][-1], {"player": 2, "col": 1, "row": 2})
        self.assertEqual(self.immediate_wins([row[:] for row in data["board"]], 1), [])

        # Diagonal: human at (0,2), (1,3), (2,4) -> block at (3,5).
        board = empty_board()
        board[2][0], board[3][0], board[4][0], board[5][0] = 1, 1, 2, 1
        board[3][1], board[4][1], board[5][1] = 1, 2, 1
        board[4][2], board[5][2] = 1, 2
        data = self.configured(board, "ai")
        self.assertEqual(self.immediate_wins([row[:] for row in board], 1), [3])
        self.assertEqual(self.immediate_wins([row[:] for row in board], 2), [])
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertEqual(data["moves"][-1], {"player": 2, "col": 3, "row": 5})
        self.assertEqual(self.immediate_wins([row[:] for row in data["board"]], 1), [])

    async def test_ai_turn_without_the_turn_does_not_mutate_anything(self):
        game, data = self.game, self.data
        before = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertTrue(turn.facts)
        self.assertEqual(data, before)
        self.assertIsNone(game.ai_delay(data))

        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        turn = await game.ai_turn(data, random.Random(1), no_model)
        finished_before = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertEqual(data, finished_before)

    async def test_ai_plays_only_legal_columns_and_respects_tactics_in_full_games(self):
        game = self.game
        wins = draws = losses = 0
        for seed in range(12):
            rng = random.Random(1000 + seed)
            data = game.start({}, rng)
            moves = 0
            while data["status"] == "playing":
                moves += 1
                self.assertLessEqual(moves, 42)
                if data["next"] == "human":
                    legal = game.public(data)["legal_columns"]
                    self.assertTrue(legal)
                    turn = game.advance(data, json.dumps({"col": rng.choice(legal)}), rng)
                else:
                    board_snapshot = [row[:] for row in data["board"]]
                    legal_before = game.legal_columns(board_snapshot)
                    ai_wins = self.immediate_wins([row[:] for row in board_snapshot], 2)
                    human_wins = self.immediate_wins([row[:] for row in board_snapshot], 1)
                    status_before = data["status"]
                    turn = await game.ai_turn(data, rng, no_model)
                    self.assertEqual(status_before, "playing")
                    chosen = data["moves"][-1]
                    self.assertEqual(chosen["player"], 2)
                    self.assertIn(chosen["col"], legal_before)
                    self.assertEqual(data["board"][chosen["row"]][chosen["col"]], 2)
                    self.assert_board_gravity(data["board"])
                    if ai_wins:
                        self.assertTrue(turn.finished)
                        self.assertEqual(turn.outcome, "bot_won")
                        self.assertIn(chosen["col"], ai_wins)
                    elif len(human_wins) == 1:
                        self.assertEqual(chosen["col"], human_wins[0])
                        self.assertFalse(turn.finished)
                        self.assertEqual(self.immediate_wins([row[:] for row in data["board"]], 1), [])
                    else:
                        self.assertFalse(turn.finished)
                        if not human_wins and data["status"] == "playing":
                            self.assertEqual(self.immediate_wins([row[:] for row in data["board"]], 1), [])
                if turn is not None and turn.finished:
                    self.assertIn(turn.outcome, ("user_won", "bot_won", "draw"))
                    self.assertEqual(data["status"], turn.outcome)
                    self.assertEqual(game.public(data)["legal_columns"], [])
                    break
            else:
                self.fail("四子棋对局在 42 手内仍未结束")
            self.assertEqual(sum(1 for row in data["board"] for cell in row if cell), moves)
            wins += data["status"] == "bot_won"
            draws += data["status"] == "draw"
            losses += data["status"] == "user_won"
        # Against random play the local search should not lose a single game.
        self.assertEqual(losses, 0)
        self.assertGreater(wins, 0)

    async def test_ai_search_is_bounded_fast_and_pure(self):
        game = self.game
        boards = []
        for seed in range(80):
            if len(boards) >= 4:
                break
            rng = random.Random(seed + 31)
            board = empty_board()
            target = min(12 + 2 * seed, 26)
            placed = 0
            while placed < target:
                legal = game.legal_columns(board)
                if not legal:
                    break
                col = rng.choice(legal)
                row = game.landing_row(board, col)
                piece = 1 if placed % 2 == 0 else 2
                board[row][col] = piece
                placed += 1
                if game.winning_cells(board, col, row, piece):
                    break
            if not self.immediate_wins([row[:] for row in board], 1) and not self.immediate_wins(
                    [row[:] for row in board], 2) and game.legal_columns(board):
                boards.append(board)
        self.assertGreaterEqual(len(boards), 3)

        total = 0.0
        for board in boards:
            snapshot = [row[:] for row in board]
            legal = game.legal_columns(board)
            started = time.perf_counter()
            col, score, nodes = game.best_move(board)
            elapsed = time.perf_counter() - started
            total += elapsed
            self.assertEqual(board, snapshot, "best_move 不得修改棋盘")
            self.assertIn(col, legal)
            self.assertIsInstance(score, int)
            self.assertIsInstance(nodes, int)
            self.assertGreaterEqual(nodes, 0)
            self.assertLessEqual(nodes, game.NODE_LIMIT)
            self.assertLess(elapsed, 1.0, "AI 单步耗时过长")
            # Deterministic: identical position, identical choice.
            self.assertEqual(game.best_move(board)[0], col)
        self.assertLess(total, 3.0)

        # The node budget is a hard cap, even when set very small.
        tight = boards[0]
        legal = game.legal_columns(tight)
        col, _score, nodes = game.best_move(tight, node_limit=40)
        self.assertIn(col, legal)
        self.assertLessEqual(nodes, 40)
        self.assertEqual(game.best_move(tight, max_depth=0)[2], 0)
        self.assertEqual(game.best_move(empty_board())[0], 3)  # center first
        center_col, _score, center_nodes = game.best_move(empty_board(), node_limit=250)
        self.assertEqual(center_col, 3)
        self.assertLessEqual(center_nodes, 250)

        self.assertGreaterEqual(game.SEARCH_DEPTH, 6)
        self.assertLessEqual(game.NODE_LIMIT, 20_000)
        self.assertTrue(0.2 <= game.AI_DELAY <= 0.8)
        self.assertEqual(game.ai_delay({"next": "ai", "status": "playing"}), game.AI_DELAY)
        self.assertEqual(game.ai_delay({"next": "ai", "status": "bot_won"}), None)
        self.assertEqual(game.ai_delay({"next": "human", "status": "playing"}), None)
        self.assertEqual(game.ai_delay({"next": "human", "status": "stopped"}), None)


class ConnectFourBridgeTests(ConnectFourBase):
    def test_describe_action(self):
        game, data = self.game, self.data
        self.assertIn("第 4 列", game.describe_action(data, '{"col": 3}'))
        self.assertIn("第 6 行", game.describe_action(data, '{"col": 3}'))
        self.assertIsInstance(game.describe_action(data, "not json"), str)
        for text in ("{}", '{"col": 7}', '{"col": -1}', '{"col": true}', "3", ""):
            message = game.describe_action(data, text)
            self.assertIsInstance(message, str)
            self.assertTrue(message)
        # A full column and out-of-range data are reported without raising.
        board = empty_board()
        for row in range(HEIGHT):
            board[row][0] = 1
        full = self.configured(board, "human")
        self.assertIn("第 1 列", game.describe_action(full, '{"col": 0}'))
        self.assertIn("满", game.describe_action(full, '{"col": 0}'))
        self.assertIsInstance(game.describe_action({}, '{"col": 3}'), str)

    async def test_scene_details_gives_recent_moves_and_winning_line(self):
        game, data = self.game, self.data
        self.assertIsNone(game.scene_details(None))
        self.assertIsNone(game.scene_details("not a view"))
        self.assertIsNone(game.scene_details({}))
        self.assertIsNone(game.scene_details([]))

        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        await game.ai_turn(data, random.Random(1), no_model)
        view = game.public(data)
        scene = game.scene_details(view)
        self.assertEqual(set(scene) >= {"summary", "move_count", "next", "status", "recent_moves"}, True)
        self.assertEqual(scene["move_count"], view["move_count"])
        self.assertEqual(scene["next"], view["next"])
        self.assertEqual(scene["status"], "playing")
        self.assertEqual(len(scene["recent_moves"]), view["move_count"])
        self.assertEqual([move["actor"] for move in scene["recent_moves"]], ["human", "ai"])
        self.assertEqual(scene["recent_moves"][0]["piece"], "琥珀子")
        self.assertEqual(scene["recent_moves"][1]["piece"], "月白子")
        self.assertIn("第 4 列第 6 行", scene["recent_moves"][0]["label"])
        self.assertEqual(scene["last_move"]["actor"], "ai")
        self.assertIn("四子棋", scene["summary"])
        self.assertIn("2 手", scene["summary"])
        self.assertIn("用户", scene["summary"])
        self.assertNotIn("winning_line", scene)
        json.dumps(scene, ensure_ascii=False)

        # Winning line is reported as human-readable coordinates.
        board = empty_board()
        for col in range(3):
            board[5][col] = 1
        data = self.configured(board, "human")
        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        scene = game.scene_details(game.public(data))
        self.assertEqual(scene["status"], "user_won")
        self.assertIn("用户", scene["summary"])
        self.assertIn("赢下这局", scene["summary"])
        self.assertEqual(len(scene["winning_line"]), 4)
        self.assertEqual(scene["winning_line"],
                         ["第 1 列第 6 行", "第 2 列第 6 行", "第 3 列第 6 行", "第 4 列第 6 行"])
        self.assertIn("四连位置", scene["summary"])
        self.assertEqual(scene["last_move"]["actor"], "human")

        # Missing or odd fields never raise; at most six recent moves are kept.
        minimal = {"move_count": 9, "next": "ai", "status": "playing", "recent_moves": [
            {"col": "bad"},
            {"actor": "human", "col": 0, "row": 5},
            {"actor": "ai", "col": 1, "row": 5},
            {"actor": "human", "col": 2, "row": 5},
            {"actor": "ai", "col": 3, "row": 5},
            {"actor": "human", "col": 4, "row": 5},
            {"actor": "ai", "col": 5, "row": 5},
            {"actor": "human", "col": 6, "row": 5},
            {"actor": "ai", "col": 0, "row": 4},
        ]}
        scene = game.scene_details(minimal)
        self.assertEqual(len(scene["recent_moves"]), 6)
        self.assertIn("AI伙伴", scene["summary"])
        scene = game.scene_details({"recent_moves": [{"actor": "ai", "col": 99, "row": 0}]})
        self.assertEqual(scene["recent_moves"], [])
        self.assertIn("四子棋", scene["summary"])

    async def test_concede_ends_game_compatibly(self):
        game, data = self.game, self.data
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(game.public(data)["status"], "stopped")
        self.assertEqual(game.public(data)["legal_columns"], [])
        self.assertIsNone(game.ai_delay(data))
        self.assertIn("收在这里", turn.facts)

        game.advance(data, json.dumps({"col": 0}), random.Random(1))
        before = copy.deepcopy(data)
        frozen = await game.ai_turn(data, random.Random(1), no_model)
        self.assertEqual(data, before)
        self.assertTrue(frozen.generated)
        self.assertEqual(game.public(data)["legal_columns"], [])

        # Conceding in the middle of a game is fine too.
        data = self.game.start({}, random.Random(5))
        game.advance(data, json.dumps({"col": 3}), random.Random(1))
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertIn("1 手", turn.facts)
        self.assertEqual(game.public(data)["move_count"], 1)
        self.assertEqual(game.public(data)["status"], "stopped")
        self.assertEqual(game.restart({}, random.Random(1), game.public(data))["status"], "playing")

    def test_hint_suggests_legal_move_without_mutating(self):
        game, data = self.game, self.data
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn("列", turn.facts)
        self.assertEqual(data, before)
        before = copy.deepcopy(data)
        self.game.advance(data, json.dumps({"col": 3}), random.Random(1))
        thinking = copy.deepcopy(data)
        waiting = game.hint(data)
        self.assertTrue(waiting.generated)
        self.assertEqual(data, thinking)
        self.assertNotEqual(before, data)

        board = empty_board()
        for col in range(3):
            board[5][col] = 1
        winning = self.configured(board, "human")
        message = game.hint(winning)
        self.assertIn("第 4 列", message.facts)
        self.assertIn("连成四子", message.facts)
        self.assertEqual(winning["next"], "human")

        stopped = self.game.start({}, random.Random(1))
        self.game.concede(stopped)
        hint = self.game.hint(stopped)
        self.assertTrue(hint.generated)
        self.assertEqual(stopped["status"], "stopped")


if __name__ == "__main__":
    unittest.main()
