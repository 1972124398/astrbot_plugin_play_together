"""Rules, tactical AI and real game progress for the two board games."""
import asyncio
import copy
import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astrbot_plugin_play_together.board_games import GomokuGame, XiangqiGame
from astrbot_plugin_play_together.games import game_key


async def no_model(*args):
    return ""


class GomokuTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.game = GomokuGame()
        self.data = self.game.start({}, random.Random(1))

    def test_all_directions_and_long_lines_win(self):
        for dx, dy in ((1, 0), (0, 1), (1, 1), (1, -1)):
            data = self.game.start({}, random)
            for i in range(4):
                data["board"][7 + i * dy][3 + i * dx] = 1
            turn = self.game.advance(data, json.dumps({"x": 3 + 4 * dx, "y": 7 + 4 * dy}), random)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "user_won")
            self.assertEqual(len(data["winning"]), 5)

    def test_invalid_or_out_of_turn_moves_do_not_change_board(self):
        for text in ('{}', '{"x":-1,"y":7}', '{"x":true,"y":7}'):
            before = copy.deepcopy(self.data)
            self.game.advance(self.data, text, random)
            self.assertEqual(self.data, before)
        self.game.advance(self.data, '{"x":7,"y":7}', random)
        before = copy.deepcopy(self.data)
        self.game.advance(self.data, '{"x":8,"y":8}', random)
        self.assertEqual(self.data, before)

    async def test_ai_wins_or_blocks_an_immediate_five(self):
        for color, expected in ((2, "bot_won"), (1, "")):
            data = self.game.start({}, random)
            for x in range(4):
                data["board"][7][x] = color
            data["next"] = "ai"
            turn = await self.game.ai_turn(data, random, no_model)
            self.assertEqual(data["board"][7][4], 2)
            self.assertEqual(turn.outcome, expected)

    async def test_model_cannot_choose_an_illegal_move(self):
        self.game.advance(self.data, '{"x":7,"y":7}', random)
        async def bad_model(*args):
            return '{"action":"99,99","line":"随便下"}'
        await self.game.ai_turn(self.data, random, bad_model)
        self.assertEqual(len(self.data["moves"]), 2)
        self.assertEqual(self.data["next"], "human")
        self.assertEqual(sum(bool(piece) for row in self.data["board"] for piece in row), 2)


class XiangqiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.game = XiangqiGame()
        self.data = self.game.start({}, random.Random(1))

    def empty(self):
        board = [[""] * 9 for _ in range(10)]
        board[0][4], board[9][4], board[5][4] = "bK", "rK", "rP"
        return board

    def test_opening_has_standard_pieces_and_legal_moves(self):
        self.assertEqual(sum(bool(piece) for row in self.data["board"] for piece in row), 32)
        moves = self.game.legal(self.data["board"], "r")
        self.assertEqual(len(moves), 44)
        self.assertIn((0, 6, 0, 5), moves)
        self.assertNotIn((0, 6, 1, 6), moves)
        self.assertEqual(game_key("象棋"), "xiangqi")

    def test_horse_leg_elephant_eye_river_and_palace(self):
        board = self.empty()
        board[7][1], board[7][2] = "rH", "rP"
        moves = self.game.pseudo(board, 1, 7)
        self.assertNotIn((3, 6), moves)
        self.assertNotIn((3, 8), moves)
        self.assertIn((0, 5), moves)
        board[9][2], board[8][3] = "rE", "rP"
        self.assertNotIn((4, 7), self.game.pseudo(board, 2, 9))
        board[5][2] = "rE"
        self.assertNotIn((4, 3), self.game.pseudo(board, 2, 5))
        board[9][3] = "rA"
        self.assertEqual(self.game.pseudo(board, 3, 9), [(4, 8)])
        self.assertNotIn((4, 6), self.game.pseudo(board, 4, 9))

    def test_cannon_screens_and_pawn_crossing(self):
        board = self.empty()
        board[7][1], board[4][1], board[1][1], board[0][1] = "rC", "rP", "bH", "bR"
        moves = self.game.pseudo(board, 1, 7)
        self.assertIn((1, 1), moves)
        self.assertNotIn((1, 4), moves)
        self.assertNotIn((1, 3), moves)
        self.assertNotIn((1, 0), moves)
        board[4][0] = "rP"
        board[4][1] = ""
        self.assertIn((1, 4), self.game.pseudo(board, 0, 4))
        self.assertNotIn((0, 5), self.game.pseudo(board, 0, 4))

    def test_kings_cannot_face_and_self_check_is_illegal(self):
        board = self.empty()
        board[5][4] = "rR"
        self.assertIn((4, 5, 4, 4), self.game.legal(board, "r"))
        self.assertNotIn((4, 5, 3, 5), self.game.legal(board, "r"))
        board[9][0], board[9][2] = "bR", "rR"
        board[5][4] = "rP"
        self.assertNotIn((2, 9, 2, 8), self.game.legal(board, "r"))

    def test_stalemate_is_a_loss(self):
        board = [[""] * 9 for _ in range(10)]
        board[0][4], board[9][4] = "bK", "rK"
        board[5][4] = "rP"
        board[2][0], board[2][3], board[2][5] = "rR", "rR", "rR"
        self.data["board"] = board
        turn = self.game.place(self.data, (0, 2, 0, 1), "r")
        self.assertFalse(self.game.in_check(self.data["board"], "b"))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("困毙", turn.facts)

    def test_illegal_submission_does_not_spend_a_turn(self):
        before = copy.deepcopy(self.data)
        self.game.advance(self.data, '{"from":[0,6],"to":[1,6]}', random)
        self.assertEqual(self.data, before)
        self.game.advance(self.data, '{"from":[0,6],"to":[0,5]}', random)
        self.assertEqual(self.data["next"], "ai")
        self.assertEqual(self.data["board"][5][0], "rP")

    async def test_local_ai_makes_a_legal_reply(self):
        self.game.advance(self.data, '{"from":[0,6],"to":[0,5]}', random)
        before = self.game.legal(self.data["board"], "b")
        await self.game.ai_turn(self.data, random, no_model)
        move = self.data["moves"][-1]
        self.assertIn(tuple(move["from"] + move["to"]), before)
        self.assertEqual(self.data["next"], "human")
        self.assertFalse(self.game.in_check(self.data["board"], "b"))

    def test_repetition_and_no_capture_draw(self):
        self.data["quiet"] = 119
        turn = self.game.place(self.data, (0, 6, 0, 5), "r")
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")

    def test_checkmate_is_a_win_and_every_evasion_keeps_the_king_safe(self):
        board = self.empty()
        board[1][0], board[2][4], board[2][2], board[2][6] = "rR", "rR", "rH", "rH"
        self.data["board"] = board
        turn = self.game.place(self.data, (4, 2, 4, 1), "r")
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("将死", turn.facts)
        board = self.empty()
        board[8][0] = "bR"
        self.assertFalse(self.game.in_check(board, "r"))
        board[8][4], board[8][0] = "bR", ""
        self.assertTrue(self.game.in_check(board, "r"))
        for move in self.game.legal(board, "r"):
            self.assertFalse(self.game.in_check(self.game.moved(board, move), "r"))

    def test_repeated_quiet_cycle_draws_instead_of_continuing_forever(self):
        moves = [(1, 9, 2, 7), (1, 0, 2, 2), (2, 7, 1, 9), (2, 2, 1, 0)]
        turn = None
        for _ in range(2):
            for index, move in enumerate(moves):
                color = "r" if index % 2 == 0 else "b"
                self.assertIn(move, self.game.legal(self.data["board"], color))
                turn = self.game.place(self.data, move, color)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")

    async def test_ai_uses_a_mating_move_when_available(self):
        board = self.empty()
        board[8][0], board[7][4], board[7][2], board[7][6] = "bR", "bR", "bH", "bH"
        self.data["board"], self.data["next"] = board, "ai"
        turn = await self.game.ai_turn(self.data, random, no_model)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")

    def test_repetition_by_one_sided_continuous_check_loses(self):
        board = self.empty()
        board[1][4] = "rR"
        self.data["board"] = board
        self.data["positions"] = [self.game.position(board, "b")]
        cycle = [(4, 0, 5, 0), (4, 1, 5, 1), (5, 0, 4, 0), (5, 1, 4, 1)]
        turn = None
        for _ in range(2):
            for index, move in enumerate(cycle):
                color = "b" if index % 2 == 0 else "r"
                self.assertIn(move, self.game.legal(self.data["board"], color))
                turn = self.game.place(self.data, move, color)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("红方持续长将", turn.facts)
