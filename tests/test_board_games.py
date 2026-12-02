"""Rules, tactical AI and real game progress for Gomoku."""
import copy
import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astrbot_plugin_play_together.board_games import GomokuGame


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
