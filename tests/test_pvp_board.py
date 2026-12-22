"""PvP contract tests for Gomoku and Chinese chess (pure standard library).

Core injects ``data["pvp"] = True`` and ``data["seat_names"] = [name0, name1]``
after ``start``.  These tests drive the two rule classes directly with that
shape; the solo suites (``test_board_games.py`` / ``test_xiangqi.py``) keep
covering the unchanged single-player behaviour.
"""

import copy
import json
import random
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astrbot_plugin_play_together.board_games import GomokuGame
from astrbot_plugin_play_together.game_api import Turn
from astrbot_plugin_play_together.xiangqi import XiangqiGame

SEATS = ["阿青", "小白"]
COORDINATE = re.compile(r"\b([A-O])(\d{1,2})\b")
CHESS_MOVE = re.compile(r"([A-I])(\d{1,2})→([A-I])(\d{1,2})")


async def forbidden_model(*args):
    raise AssertionError("PvP must never ask a model for a move")


def gomoku_pvp(game, names=SEATS):
    data = game.start({}, random.Random(1))
    data["pvp"] = True
    data["seat_names"] = list(names)
    return data


def xiangqi_pvp(game, names=SEATS):
    data = game.start({}, random.Random(1))
    data["pvp"] = True
    data["seat_names"] = list(names)
    return data


class GomokuPvpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.game = GomokuGame()
        self.rng = random.Random(1)
        self.data = gomoku_pvp(self.game)

    def assertMeta(self, data):
        self.assertIs(data["pvp"], True)
        self.assertEqual(data["seat_names"], SEATS)

    def test_start_and_restart_seed_pvp_meta(self):
        fresh = self.game.start({"pvp": True, "seat_names": SEATS}, self.rng)
        self.assertMeta(fresh)
        again = self.game.restart({"pvp": True, "seat_names": SEATS}, self.rng, {})
        self.assertMeta(again)
        # Explicit pvp options may recover names from the previous public view.
        partial = self.game.restart({"pvp": True}, self.rng, self.game.public(self.data))
        self.assertMeta(partial)
        # A plain solo start/restart (empty previous view) stays solo.  A PvP
        # rematch may also pass the previous pvp view: flags survive.  The shell
        # filters pvp/seat_names out of previous views for real solo rooms.
        solo = self.game.start({}, self.rng)
        self.assertNotIn("pvp", solo)
        self.assertNotIn("pvp", self.game.restart({}, self.rng, {}))
        rematch = self.game.restart({}, self.rng, self.game.public(self.data))
        self.assertMeta(rematch)
        self.assertEqual(rematch["board"], [[0] * 15 for _ in range(15)])
        self.assertEqual(rematch["moves"], [])

    def test_opening_instructions_and_public_are_neutral(self):
        turn = self.game.opening(self.data)
        self.assertTrue(turn.generated)
        for name in SEATS:
            self.assertIn(name, turn.facts)
        self.assertIn("黑", turn.facts)
        self.assertIn("白", turn.facts)
        for forbidden in ("伙伴", "我", "你"):
            self.assertNotIn(forbidden, turn.facts)
        rules = self.game.instructions(self.data)
        for name in SEATS:
            self.assertIn(name, rules)
        self.assertNotIn("伙伴", rules)
        view = self.game.public(self.data)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], SEATS)
        self.assertEqual(view["sides"], ["黑方", "白方"])
        self.assertEqual(view["outcome"], "")
        self.assertIn("黑方", view["coordinates"])
        self.assertIn("白方", view["coordinates"])
        self.assertNotIn("AI", view["coordinates"])
        self.assertNotIn("用户", view["coordinates"])
        self.assertEqual(view["rules"], rules)
        json.dumps(view, ensure_ascii=False)

    def test_both_sides_move_alternately_with_their_own_piece(self):
        self.assertEqual(self.data["next"], "human")
        turn = self.game.advance(self.data, '{"x":7,"y":7}', self.rng)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(self.data["next"], "ai")
        self.assertEqual(self.data["board"][7][7], 1)
        self.assertEqual(self.data["moves"][-1], {"x": 7, "y": 7, "color": 1})
        for name in SEATS:
            self.assertIn(name, turn.facts)
        self.assertNotIn("伙伴", turn.facts)
        self.assertMeta(self.data)

        turn = self.game.advance(self.data, '{"x":7,"y":8}', self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["next"], "human")
        self.assertEqual(self.data["board"][8][7], 2)
        self.assertEqual(self.data["moves"][-1], {"x": 7, "y": 8, "color": 2})
        self.assertIn("白子", turn.facts)
        self.assertIn("小白", turn.facts)
        self.assertNotIn("伙伴", turn.facts)
        self.assertMeta(self.data)

        # Back to seat 0: black again.
        self.game.advance(self.data, '{"x":8,"y":8}', self.rng)
        self.assertEqual(self.data["board"][8][8], 1)
        self.assertEqual(self.data["next"], "ai")
        self.assertMeta(self.data)

    def test_invalid_or_wrong_phase_payloads_never_change_state(self):
        bad_inputs = [
            "", "not-json", "[]", "{}", '{"x":-1,"y":7}', '{"x":15,"y":7}',
            '{"x":true,"y":7}', '{"x":7,"y":true}', '{"x":7}', '{"y":7}',
            '{"x":7.0,"y":7}', '{"x":"7","y":7}',
        ]
        self.game.advance(self.data, '{"x":7,"y":7}', self.rng)
        for text in bad_inputs:
            before = copy.deepcopy(self.data)
            turn = self.game.advance(self.data, text, self.rng)
            self.assertIsInstance(turn, Turn)
            self.assertFalse(turn.finished)
            self.assertEqual(self.data, before, text)
        before = copy.deepcopy(self.data)
        # Occupied point during seat 1's turn.
        self.game.advance(self.data, '{"x":7,"y":7}', self.rng)
        self.assertEqual(self.data, before)

    def test_finished_state_rejects_further_moves(self):
        for x in range(4):
            self.data["board"][7][x] = 1
        turn = self.game.advance(self.data, '{"x":4,"y":7}', self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(self.data["next"], "finished")
        before = copy.deepcopy(self.data)
        for text in ('{"x":0,"y":0}', "{}", ""):
            reply = self.game.advance(self.data, text, self.rng)
            self.assertIsInstance(reply, Turn)
            self.assertFalse(reply.finished)
            self.assertEqual(self.data, before)

    def test_win_outcomes_map_to_seat_zero_and_seat_one(self):
        # Seat 0 (black) makes five.
        data = gomoku_pvp(self.game)
        for x in range(4):
            data["board"][7][x] = 1
        turn = self.game.advance(data, '{"x":4,"y":7}', self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["outcome"], "user_won")
        self.assertEqual(len(data["winning"]), 5)
        self.assertIn("阿青", turn.facts)
        self.assertNotIn("你", turn.facts)
        self.assertNotIn("我", turn.facts)
        self.assertNotIn("伙伴", turn.facts)
        self.assertTrue(turn.generated)
        self.assertMeta(data)

        # Seat 1 (white) makes five.
        data = gomoku_pvp(self.game)
        for x in range(4):
            data["board"][7][x] = 2
        data["next"] = "ai"
        turn = self.game.advance(data, '{"x":4,"y":7}', self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertEqual(len(data["winning"]), 5)
        self.assertIn("小白", turn.facts)
        for forbidden in ("你", "我", "伙伴"):
            self.assertNotIn(forbidden, turn.facts)
        self.assertMeta(data)
        self.assertEqual(self.game.public(data)["outcome"], "bot_won")

    def test_full_board_is_a_draw(self):
        board = [[(1 if ((x + 2 * y) // 3) % 2 == 0 else 2) for x in range(15)] for y in range(15)]
        board[7][7] = 0
        self.data["board"] = board
        self.data["moves"] = [{"x": x, "y": y, "color": board[y][x]}
                              for y in range(15) for x in range(15) if board[y][x]]
        self.assertEqual(len(self.data["moves"]), 224)
        turn = self.game.advance(self.data, '{"x":7,"y":7}', self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertEqual(self.data["next"], "finished")
        self.assertEqual(self.data["outcome"], "draw")
        self.assertIn("和棋", turn.facts)
        self.assertTrue(turn.generated)
        for forbidden in ("你", "我", "伙伴"):
            self.assertNotIn(forbidden, turn.facts)
        self.assertMeta(self.data)
        self.assertEqual(self.game.public(self.data)["outcome"], "draw")

    def test_concede_forfeits_for_the_side_to_move(self):
        turn = self.game.concede(self.data)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(self.data["next"], "finished")
        self.assertEqual(self.data["outcome"], "bot_won")
        self.assertEqual(turn.facts, "阿青 认输了，这局由 小白 拿下。")
        self.assertMeta(self.data)

        data = gomoku_pvp(self.game)
        self.game.advance(data, '{"x":7,"y":7}', self.rng)
        self.assertEqual(data["next"], "ai")
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["outcome"], "user_won")
        self.assertEqual(turn.facts, "小白 认输了，这局由 阿青 拿下。")
        self.assertMeta(data)

    def test_concede_after_finish_keeps_the_original_result(self):
        # Seat 0 wins on the board, then a late concede arrives.
        data = gomoku_pvp(self.game)
        for x in range(4):
            data["board"][7][x] = 1
        win = self.game.advance(data, '{"x":4,"y":7}', self.rng)
        self.assertEqual(win.outcome, "user_won")
        before = copy.deepcopy(data)
        late = self.game.concede(data)
        self.assertTrue(late.finished)
        self.assertEqual(late.outcome, "user_won")
        self.assertNotIn("认输", late.facts)
        self.assertEqual(data, before)
        # Even if the stored outcome was dropped, derive it from the win line.
        del data["outcome"]
        before = copy.deepcopy(data)
        late = self.game.concede(data)
        self.assertEqual(late.outcome, "user_won")
        self.assertEqual(data, before)

        # Seat 1 wins, then a late concede arrives.
        data = gomoku_pvp(self.game)
        for x in range(4):
            data["board"][7][x] = 2
        data["next"] = "ai"
        win = self.game.advance(data, '{"x":4,"y":7}', self.rng)
        self.assertEqual(win.outcome, "bot_won")
        before = copy.deepcopy(data)
        late = self.game.concede(data)
        self.assertEqual(late.outcome, "bot_won")
        self.assertEqual(data, before)

        # Draw, then a late concede arrives.
        board = [[(1 if ((x + 2 * y) // 3) % 2 == 0 else 2) for x in range(15)] for y in range(15)]
        board[7][7] = 0
        data = gomoku_pvp(self.game)
        data["board"] = board
        data["moves"] = [{"x": x, "y": y, "color": board[y][x]}
                         for y in range(15) for x in range(15) if board[y][x]]
        self.game.advance(data, '{"x":7,"y":7}', self.rng)
        before = copy.deepcopy(data)
        late = self.game.concede(data)
        self.assertEqual(late.outcome, "draw")
        self.assertEqual(data, before)

    async def test_ai_delay_is_none_and_ai_turn_is_harmless_in_pvp(self):
        self.assertIsNone(self.game.ai_delay(self.data))
        before = copy.deepcopy(self.data)
        turn = await self.game.ai_turn(self.data, self.rng, forbidden_model)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(self.data, before)

        self.game.advance(self.data, '{"x":7,"y":7}', self.rng)
        self.assertEqual(self.data["next"], "ai")
        self.assertIsNone(self.game.ai_delay(self.data))
        before = copy.deepcopy(self.data)
        turn = await self.game.ai_turn(self.data, self.rng, forbidden_model)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, before)
        self.assertEqual(self.data["next"], "ai")
        self.assertMeta(self.data)

    def test_hint_is_legal_for_the_side_to_move_and_never_mutates(self):
        before = copy.deepcopy(self.data)
        turn = self.game.hint(self.data)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, before)
        match = COORDINATE.search(turn.facts)
        self.assertIsNotNone(match, turn.facts)
        x, y = ord(match.group(1)) - 65, int(match.group(2)) - 1
        self.assertEqual(self.data["board"][y][x], 0)
        for forbidden in ("AI", "伙伴", "搜索"):
            self.assertNotIn(forbidden, turn.facts)

        self.game.advance(self.data, '{"x":7,"y":7}', self.rng)
        self.assertEqual(self.data["next"], "ai")
        before = copy.deepcopy(self.data)
        turn = self.game.hint(self.data)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, before)
        match = COORDINATE.search(turn.facts)
        self.assertIsNotNone(match, turn.facts)
        x, y = ord(match.group(1)) - 65, int(match.group(2)) - 1
        self.assertEqual(self.data["board"][y][x], 0)

        # White to move must be told to block black's open four.
        data = gomoku_pvp(self.game)
        for x in range(3, 7):
            data["board"][7][x] = 1
        data["next"] = "ai"
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        match = COORDINATE.search(turn.facts)
        self.assertIsNotNone(match, turn.facts)
        self.assertIn(match.group(0), {"H8", "C8"})

    def test_hint_after_finish_is_friendly_and_does_not_mutate(self):
        for x in range(4):
            self.data["board"][7][x] = 1
        self.game.advance(self.data, '{"x":4,"y":7}', self.rng)
        before = copy.deepcopy(self.data)
        turn = self.game.hint(self.data)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, before)

    def test_describe_action_follows_the_side_that_moved(self):
        self.assertEqual(self.game.describe_action(self.data, '{"x":7,"y":7}'), "黑子落在 H8。")
        self.assertEqual(self.game.describe_action(self.data, '{"x":0,"y":0}'), "黑子落在 A1。")
        self.assertEqual(self.game.describe_action(self.data, '{"x":99,"y":0}'), "选择了一个落点。")
        self.game.advance(self.data, '{"x":7,"y":7}', self.rng)
        self.assertEqual(self.data["next"], "ai")
        self.assertEqual(self.game.describe_action(self.data, '{"x":1,"y":2}'), "白子落在 B3。")
        self.assertNotIn("我", self.game.describe_action(self.data, "bad"))

    def test_public_and_scene_details_expose_pvp_but_no_internals(self):
        self.game.advance(self.data, '{"x":7,"y":7}', self.rng)
        self.game.advance(self.data, '{"x":7,"y":8}', self.rng)
        view = self.game.public(self.data)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], SEATS)
        self.assertEqual(view["sides"], ["黑方", "白方"])
        self.assertEqual(view["outcome"], "")
        self.assertEqual([item["seat"] for item in view["recent_moves"]], [0, 1])
        self.assertEqual([item["actor"] for item in view["recent_moves"]], ["human", "ai"])
        for key in ("positions", "checks", "quiet", "candidates", "ranked"):
            self.assertNotIn(key, view)
        scene = self.game.scene_details(view)
        self.assertIs(scene["pvp"], True)
        self.assertEqual(scene["seat_names"], SEATS)
        self.assertEqual(scene["move_count"], 2)
        self.assertEqual(len(scene["recent_moves"]), 2)

        win_data = gomoku_pvp(self.game)
        for x in range(4):
            win_data["board"][7][x] = 1
        self.game.advance(win_data, '{"x":4,"y":7}', self.rng)
        win_view = self.game.public(win_data)
        self.assertEqual(win_view["outcome"], "user_won")
        json.dumps(win_view, ensure_ascii=False)

    def test_missing_or_malformed_seat_names_fall_back_safely(self):
        for names in (None, [], ["", 5], ["  ", "小明"], "bad"):
            data = self.game.start({}, self.rng)
            data["pvp"] = True
            if names is not None:
                data["seat_names"] = names
            turn = self.game.opening(data)
            self.assertIn("玩家 1", turn.facts)
            view = self.game.public(data)
            self.assertEqual(len(view["seat_names"]), 2)
            self.assertTrue(all(isinstance(name, str) and name for name in view["seat_names"]))
            reply = self.game.advance(data, '{"x":7,"y":7}', self.rng)
            self.assertFalse(reply.finished)
            concede = self.game.concede(data)
            self.assertEqual(concede.outcome, "user_won")
            self.assertIn("认输了", concede.facts)

    def test_solo_paths_are_unchanged(self):
        data = self.game.start({}, self.rng)
        self.assertNotIn("pvp", data)
        self.assertEqual(self.game.opening(data).facts,
                         "你执黑先走，我执白。横、竖、斜连成五子就赢，没有禁手。点棋盘交叉点落子吧。")
        self.assertEqual(self.game.ai_delay(data), None)
        self.game.advance(data, '{"x":7,"y":7}', self.rng)
        self.assertEqual(self.game.ai_delay(data), 0.35)
        self.assertEqual(self.game.advance(data, "{}", self.rng).facts, "等我把这一子落好，我们再继续。")
        self.assertEqual(self.game.describe_action(data, '{"x":1,"y":2}'), "黑子落在 B3。")
        solo_view = self.game.public(data)
        self.assertNotIn("pvp", solo_view)
        self.assertIn("AI白子", solo_view["coordinates"])
        self.assertNotIn("seat", solo_view["recent_moves"][0])
        scene = self.game.scene_details(solo_view)
        self.assertNotIn("pvp", scene)
        solo_hint = self.game.hint(self.game.start({}, self.rng))
        self.assertNotIn("提示：", solo_hint.facts)
        self.assertIn("可以看看", solo_hint.facts)
        turn = self.game.concede(data)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(turn.facts, "这局先让我赢一次。棋盘给你收好了，想再来我们就重新摆。")
        self.assertEqual(self.game.hint(data).facts, "我还在落子，等我一下就好。")


class XiangqiPvpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.game = XiangqiGame()
        self.rng = random.Random(1)
        self.data = xiangqi_pvp(self.game)

    def assertMeta(self, data):
        self.assertIs(data["pvp"], True)
        self.assertEqual(data["seat_names"], SEATS)

    def empty(self):
        board = [[""] * 9 for _ in range(10)]
        board[0][4], board[9][4], board[5][4] = "bK", "rK", "rP"
        return board

    def prepare(self, board, next_side):
        data = xiangqi_pvp(self.game)
        data["board"] = board
        data["next"] = next_side
        data["positions"] = [self.game.position(board, "b" if next_side == "ai" else "r")]
        data["checks"] = []
        data["quiet"] = 0
        data["checked"] = self.game.in_check(board, "b" if next_side == "ai" else "r")
        return data

    def submit(self, data, move):
        return self.game.advance(data, json.dumps({"from": list(move[:2]), "to": list(move[2:])}), self.rng)

    def test_start_and_restart_seed_pvp_meta(self):
        fresh = self.game.start({"pvp": True, "seat_names": SEATS}, self.rng)
        self.assertMeta(fresh)
        again = self.game.restart({"pvp": True, "seat_names": SEATS}, self.rng, {})
        self.assertMeta(again)
        partial = self.game.restart({"pvp": True}, self.rng, self.game.public(self.data))
        self.assertMeta(partial)
        # A plain solo start/restart (empty previous view) stays solo.  A PvP
        # rematch may also pass the previous pvp view: flags survive.  The shell
        # filters pvp/seat_names out of previous views for real solo rooms.
        solo = self.game.start({}, self.rng)
        self.assertNotIn("pvp", solo)
        self.assertNotIn("pvp", self.game.restart({}, self.rng, {}))
        rematch = self.game.restart({}, self.rng, self.game.public(self.data))
        self.assertMeta(rematch)
        self.assertEqual(rematch["next"], "human")
        self.assertEqual(rematch["moves"], [])
        self.assertEqual(rematch["quiet"], 0)

    def test_opening_instructions_and_public_are_neutral(self):
        turn = self.game.opening(self.data)
        self.assertTrue(turn.generated)
        for name in SEATS:
            self.assertIn(name, turn.facts)
        self.assertIn("红", turn.facts)
        self.assertIn("黑", turn.facts)
        for forbidden in ("伙伴", "我", "你"):
            self.assertNotIn(forbidden, turn.facts)
        view = self.game.public(self.data)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], SEATS)
        self.assertEqual(view["sides"], ["红方", "黑方"])
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["legal_moves"], self.game.legal(self.data["board"], "r"))
        self.assertEqual(len(view["legal_moves"]), 44)
        self.assertIn("红方", view["coordinates"])
        self.assertIn("黑方", view["coordinates"])
        self.assertNotIn("AI", view["coordinates"])
        self.assertNotIn("用户", view["coordinates"])
        for key in ("positions", "checks", "moves", "ranked"):
            self.assertNotIn(key, view)
        self.assertEqual(view["rules"], self.game.instructions(self.data))
        json.dumps(view, ensure_ascii=False)

    def test_red_and_black_move_alternately(self):
        self.assertEqual(self.data["next"], "human")
        turn = self.submit(self.data, (0, 6, 0, 5))
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(self.data["next"], "ai")
        self.assertEqual(self.data["board"][5][0], "rP")
        self.assertEqual(self.data["board"][6][0], "")
        self.assertEqual(self.data["moves"][-1]["piece"], "rP")
        self.assertIn("阿青", turn.facts)
        self.assertIn("小白", turn.facts)
        self.assertNotIn("伙伴", turn.facts)
        self.assertMeta(self.data)

        # Seat 1 (black) sees black's own legal moves in public.
        view = self.game.public(self.data)
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["legal_moves"], self.game.legal(self.data["board"], "b"))
        self.assertGreater(len(view["legal_moves"]), 0)

        turn = self.submit(self.data, (0, 3, 0, 4))
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["next"], "human")
        self.assertEqual(self.data["board"][4][0], "bP")
        self.assertEqual(self.data["moves"][-1]["piece"], "bP")
        self.assertIn("小白", turn.facts)
        self.assertIn("阿青", turn.facts)
        self.assertIn("走卒", turn.facts)
        self.assertMeta(self.data)

        view = self.game.public(self.data)
        self.assertEqual(view["legal_moves"], self.game.legal(self.data["board"], "r"))
        self.assertEqual([move["seat"] for move in view["recent_moves"]], [0, 1])
        self.assertEqual([move["actor"] for move in view["recent_moves"]], ["human", "ai"])

    def test_wrong_side_payloads_and_illegal_moves_change_nothing(self):
        # Black tries to move during seat 0's turn.
        black_move = self.game.legal(self.data["board"], "b")[0]
        before = copy.deepcopy(self.data)
        self.submit(self.data, black_move)
        self.assertEqual(self.data, before)

        self.submit(self.data, (0, 6, 0, 5))
        self.assertEqual(self.data["next"], "ai")
        # Red tries to move during seat 1's turn.
        red_move = self.game.legal(self.data["board"], "r")[0]
        before = copy.deepcopy(self.data)
        self.submit(self.data, red_move)
        self.assertEqual(self.data, before)
        # Malformed or illegal payloads are rejected too.
        for text in ("", "not-json", "[]", "{}", '{"from":[0,6],"to":[1,6]}',
                     '{"from":[0,6],"to":[0,4]}', '{"from":[0,6],"to":[9,9]}',
                     '{"from":[true,6],"to":[0,5]}', '{"from":[0,6,2],"to":[0,5]}',
                     '{"from":"0,6","to":"0,5"}'):
            before = copy.deepcopy(self.data)
            turn = self.game.advance(self.data, text, self.rng)
            self.assertIsInstance(turn, Turn)
            self.assertFalse(turn.finished)
            self.assertEqual(self.data, before, text)
        # The side to move can still move legally afterwards.
        turn = self.submit(self.data, black_move)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["next"], "human")
        self.assertMeta(self.data)

    def test_king_face_and_self_check_rules_apply_to_seat_one(self):
        board = [[""] * 9 for _ in range(10)]
        board[0][4], board[9][4], board[5][4] = "bK", "rK", "bR"
        data = self.prepare(board, "ai")
        before = copy.deepcopy(data)
        # Moving the blocking rook off the kings' file exposes the generals.
        turn = self.submit(data, (4, 5, 3, 5))
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        # Moving along the same file is still legal.
        turn = self.submit(data, (4, 5, 4, 6))
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["board"][6][4], "bR")

        # A black piece cannot be moved while the red side is to move.
        data = self.prepare(board, "human")
        before = copy.deepcopy(data)
        self.submit(data, (4, 5, 4, 6))
        self.assertEqual(data, before)

    def test_checkmate_outcomes_map_to_each_seat(self):
        # Seat 0 (red) mates black.
        board = self.empty()
        board[1][0], board[2][4], board[2][2], board[2][6] = "rR", "rR", "rH", "rH"
        data = self.prepare(board, "human")
        turn = self.submit(data, (4, 2, 4, 1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["outcome"], "user_won")
        self.assertTrue(data["checked"])
        self.assertEqual(turn.facts, "将死！阿青 拿下这一局。")
        self.assertTrue(turn.generated)
        self.assertMeta(data)

        # Seat 1 (black) mates red.
        board = self.empty()
        board[8][0], board[7][4], board[7][2], board[7][6] = "bR", "bR", "bH", "bH"
        data = self.prepare(board, "ai")
        turn = self.submit(data, (4, 7, 4, 8))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertTrue(data["checked"])
        self.assertEqual(turn.facts, "将死！小白 拿下这一局。")
        self.assertMeta(data)
        self.assertEqual(self.game.public(data)["outcome"], "bot_won")
        self.assertEqual(self.game.public(data)["legal_moves"], [])

    def test_stalemate_outcomes_map_to_each_seat(self):
        # Seat 0 (red) stalemates black.
        board = self.empty()
        board[2][0], board[2][3], board[2][5] = "rR", "rR", "rR"
        data = self.prepare(board, "human")
        turn = self.submit(data, (0, 2, 0, 1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertFalse(data["checked"])
        self.assertEqual(turn.facts, "困毙！阿青 拿下这一局。")
        self.assertEqual(data["outcome"], "user_won")

        # Seat 1 (black) stalemates red.
        board = [[""] * 9 for _ in range(10)]
        board[0][4], board[9][4], board[4][4] = "bK", "rK", "bP"
        board[7][0], board[7][3], board[7][5] = "bR", "bR", "bR"
        data = self.prepare(board, "ai")
        turn = self.submit(data, (0, 7, 0, 8))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertFalse(data["checked"])
        self.assertEqual(turn.facts, "困毙！小白 拿下这一局。")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertMeta(data)

    def test_threefold_repetition_is_a_draw_for_both_sides(self):
        moves = [(1, 9, 2, 7), (1, 0, 2, 2), (2, 7, 1, 9), (2, 2, 1, 0)]
        final = None
        for _ in range(2):
            for move in moves:
                final = self.submit(self.data, move)
                self.assertIsInstance(final, Turn)
        self.assertTrue(final.finished)
        self.assertEqual(final.outcome, "draw")
        self.assertEqual(self.data["next"], "finished")
        self.assertEqual(self.data["outcome"], "draw")
        self.assertEqual(final.facts, "同一局面出现三次，这局收为和棋。")
        self.assertTrue(final.generated)
        self.assertNotIn("我们", final.facts)
        self.assertMeta(self.data)

    def test_continuous_check_loses_for_either_seat(self):
        # Red (seat 0) keeps checking with a rook -> red loses, seat 1 wins.
        board = [[""] * 9 for _ in range(10)]
        board[0][4], board[9][4], board[5][4] = "bK", "rK", "rP"
        board[1][4] = "rR"
        data = self.prepare(board, "ai")
        cycle = [(4, 0, 5, 0), (4, 1, 5, 1), (5, 0, 4, 0), (5, 1, 4, 1)]
        final = None
        for _ in range(2):
            for move in cycle:
                final = self.submit(data, move)
                self.assertIsInstance(final, Turn)
        self.assertTrue(final.finished)
        self.assertEqual(final.outcome, "bot_won")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertEqual(final.facts, "局面三次重复，阿青 持续长将，按休闲规则判负，小白 获胜。")
        self.assertTrue(final.generated)
        self.assertMeta(data)

        # Black (seat 1) keeps checking with a rook -> black loses, seat 0 wins.
        board = [[""] * 9 for _ in range(10)]
        board[0][4], board[9][4], board[4][4] = "bK", "rK", "bP"
        board[8][4] = "bR"
        data = self.prepare(board, "human")
        cycle = [(4, 9, 5, 9), (4, 8, 5, 8), (5, 9, 4, 9), (5, 8, 4, 8)]
        final = None
        for _ in range(2):
            for move in cycle:
                final = self.submit(data, move)
                self.assertIsInstance(final, Turn)
        self.assertTrue(final.finished)
        self.assertEqual(final.outcome, "user_won")
        self.assertEqual(data["outcome"], "user_won")
        self.assertEqual(final.facts, "局面三次重复，小白 持续长将，按休闲规则判负，阿青 获胜。")
        self.assertMeta(data)

    def test_quiet_move_limit_draws_when_either_side_moves_without_capture(self):
        data = xiangqi_pvp(self.game)
        data["quiet"] = 119
        turn = self.submit(data, (0, 6, 0, 5))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertEqual(data["outcome"], "draw")
        self.assertEqual(data["next"], "finished")
        self.assertIn("和棋", turn.facts)
        self.assertMeta(data)

        data = xiangqi_pvp(self.game)
        data["quiet"] = 119
        data["next"] = "ai"
        turn = self.submit(data, (0, 3, 0, 4))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertEqual(data["outcome"], "draw")
        self.assertEqual(data["next"], "finished")
        self.assertTrue(turn.generated)
        self.assertMeta(data)

    def test_concede_forfeits_for_the_side_to_move(self):
        turn = self.game.concede(self.data)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(self.data["next"], "finished")
        self.assertEqual(self.data["outcome"], "bot_won")
        self.assertEqual(turn.facts, "阿青 认输了，这局由 小白 拿下。")
        self.assertMeta(self.data)

        data = xiangqi_pvp(self.game)
        self.submit(data, (0, 6, 0, 5))
        self.assertEqual(data["next"], "ai")
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["outcome"], "user_won")
        self.assertEqual(turn.facts, "小白 认输了，这局由 阿青 拿下。")
        self.assertMeta(data)

    def test_concede_after_finish_keeps_the_original_result(self):
        # Seat 0 wins by checkmate, then a late concede arrives.
        board = self.empty()
        board[1][0], board[2][4], board[2][2], board[2][6] = "rR", "rR", "rH", "rH"
        data = self.prepare(board, "human")
        win = self.submit(data, (4, 2, 4, 1))
        self.assertEqual(win.outcome, "user_won")
        before = copy.deepcopy(data)
        late = self.game.concede(data)
        self.assertTrue(late.finished)
        self.assertEqual(late.outcome, "user_won")
        self.assertNotIn("认输", late.facts)
        self.assertEqual(data, before)

        # Seat 1 wins by checkmate, then a late concede arrives.
        board = self.empty()
        board[8][0], board[7][4], board[7][2], board[7][6] = "bR", "bR", "bH", "bH"
        data = self.prepare(board, "ai")
        win = self.submit(data, (4, 7, 4, 8))
        self.assertEqual(win.outcome, "bot_won")
        before = copy.deepcopy(data)
        late = self.game.concede(data)
        self.assertEqual(late.outcome, "bot_won")
        self.assertEqual(data, before)
        self.assertMeta(data)

        # A repetition draw is also not overwritten.
        data = xiangqi_pvp(self.game)
        moves = [(1, 9, 2, 7), (1, 0, 2, 2), (2, 7, 1, 9), (2, 2, 1, 0)]
        for _ in range(2):
            for move in moves:
                self.submit(data, move)
        self.assertEqual(data["outcome"], "draw")
        before = copy.deepcopy(data)
        late = self.game.concede(data)
        self.assertEqual(late.outcome, "draw")
        self.assertEqual(data, before)

    async def test_ai_delay_is_none_and_ai_turn_is_harmless_in_pvp(self):
        self.assertIsNone(self.game.ai_delay(self.data))
        before = copy.deepcopy(self.data)
        turn = await self.game.ai_turn(self.data, self.rng, forbidden_model)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(self.data, before)

        self.submit(self.data, (0, 6, 0, 5))
        self.assertEqual(self.data["next"], "ai")
        self.assertIsNone(self.game.ai_delay(self.data))
        before = copy.deepcopy(self.data)
        turn = await self.game.ai_turn(self.data, self.rng, forbidden_model)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, before)
        self.assertEqual(self.data["next"], "ai")
        self.assertMeta(self.data)

    def test_hint_suggests_a_legal_move_for_either_side_without_mutating(self):
        before = copy.deepcopy(self.data)
        turn = self.game.hint(self.data)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, before)
        match = CHESS_MOVE.search(turn.facts)
        self.assertIsNotNone(match, turn.facts)
        move = (ord(match.group(1)) - 65, int(match.group(2)) - 1,
                ord(match.group(3)) - 65, int(match.group(4)) - 1)
        self.assertIn(move, self.game.legal(self.data["board"], "r"))
        for forbidden in ("AI", "伙伴", "搜索"):
            self.assertNotIn(forbidden, turn.facts)

        # After red moves it is seat 1's (black) turn: suggestion must be black's.
        self.submit(self.data, (0, 6, 0, 5))
        self.assertEqual(self.data["next"], "ai")
        before = copy.deepcopy(self.data)
        turn = self.game.hint(self.data)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, before)
        match = CHESS_MOVE.search(turn.facts)
        self.assertIsNotNone(match, turn.facts)
        move = (ord(match.group(1)) - 65, int(match.group(2)) - 1,
                ord(match.group(3)) - 65, int(match.group(4)) - 1)
        self.assertIn(move, self.game.legal(self.data["board"], "b"))

        # With a mate in one available, the hint points at a mating move.
        board = self.empty()
        board[8][0], board[7][4], board[7][2], board[7][6] = "bR", "bR", "bH", "bH"
        data = self.prepare(board, "ai")
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        match = CHESS_MOVE.search(turn.facts)
        self.assertIsNotNone(match, turn.facts)
        move = (ord(match.group(1)) - 65, int(match.group(2)) - 1,
                ord(match.group(3)) - 65, int(match.group(4)) - 1)
        self.assertIn(move, self.game.legal(board, "b"))
        self.assertEqual(self.game.legal(self.game.moved(board, move), "r"), [])

    def test_hint_after_finish_is_friendly_and_does_not_mutate(self):
        data = xiangqi_pvp(self.game)
        data["quiet"] = 119
        self.submit(data, (0, 6, 0, 5))
        self.assertEqual(data["next"], "finished")
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)

    def test_describe_action_uses_side_to_move(self):
        self.assertEqual(self.game.describe_action(self.data, '{"from":[0,6],"to":[0,5]}'),
                         "红方走棋：A7→A6")
        self.assertEqual(self.game.describe_action(self.data, "bad"), "选择了一步棋。")
        self.submit(self.data, (0, 6, 0, 5))
        self.assertEqual(self.data["next"], "ai")
        self.assertEqual(self.game.describe_action(self.data, '{"from":[0,3],"to":[0,4]}'),
                         "黑方走棋：A4→A5")
        self.assertNotIn("我", self.game.describe_action(self.data, '{"from":[9,9],"to":[0,0]}'))

    def test_public_and_scene_details_expose_pvp_but_no_internals(self):
        view = self.game.public(self.data)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], SEATS)
        self.assertEqual(view["sides"], ["红方", "黑方"])
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["legal_moves"], self.game.legal(self.data["board"], "r"))
        self.assertEqual(view["recent_moves"], [])
        self.assertEqual(self.game.scene_details(view)["seat_names"], SEATS)
        self.assertIs(self.game.scene_details(view)["pvp"], True)
        json.dumps(view, ensure_ascii=False)

    def test_missing_or_malformed_seat_names_fall_back_safely(self):
        for names in (None, [], ["", 5], ["  ", "小明"], "bad"):
            data = self.game.start({}, self.rng)
            data["pvp"] = True
            if names is not None:
                data["seat_names"] = names
            turn = self.game.opening(data)
            self.assertIn("玩家 1", turn.facts)
            view = self.game.public(data)
            self.assertEqual(len(view["seat_names"]), 2)
            self.assertTrue(all(isinstance(name, str) and name for name in view["seat_names"]))
            reply = self.game.advance(data, '{"from":[0,6],"to":[0,5]}', self.rng)
            self.assertFalse(reply.finished)
            concede = self.game.concede(data)
            self.assertEqual(concede.outcome, "user_won")
            self.assertIn("认输了", concede.facts)

    def test_solo_paths_are_unchanged(self):
        data = self.game.start({}, self.rng)
        self.assertNotIn("pvp", data)
        self.assertEqual(self.game.opening(data).facts,
                         "你执红先走，我执黑。先点自己的棋子，再点亮起的落点；将军时必须应将，困毙也算负。这是休闲对局，三次重复局面和六十回合未吃子会收为和棋，长将者判负。")
        self.assertEqual(self.game.ai_delay(data), None)
        solo_view = self.game.public(data)
        self.assertNotIn("pvp", solo_view)
        self.assertIn("AI黑方", solo_view["coordinates"])
        self.assertEqual(len(solo_view["legal_moves"]), 44)
        turn = self.game.advance(data, '{"from":[0,6],"to":[0,5]}', self.rng)
        self.assertEqual(turn.facts, "你走兵：A7→A6。轮到我了。")
        self.assertEqual(self.game.ai_delay(data), 0.35)
        self.assertEqual(self.game.advance(data, '{"from":[0,3],"to":[0,4]}', self.rng).facts,
                         "等我走完黑方这一手，再轮到你。")
        solo_view = self.game.public(data)
        self.assertEqual(solo_view["legal_moves"], [])
        self.assertEqual(solo_view["recent_moves"][0]["actor"], "human")
        self.assertNotIn("seat", solo_view["recent_moves"][0])
        self.assertNotIn("pvp", self.game.scene_details(solo_view))
        self.assertEqual(self.game.describe_action(data, '{"from":[0,3],"to":[0,4]}'),
                         "红方走棋：A4→A5")
        self.assertEqual(self.game.hint(data).facts, "先等我走好这一手，棋盘会亮起你的合法落点。")
        solo = self.game.start({}, self.rng)
        turn = self.game.concede(solo)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(turn.facts, "这局先收好，让我得意一小会儿。下次我们再摆一盘。")
        self.assertEqual(solo["next"], "finished")
        self.assertEqual(self.game.hint(solo).facts, "先等我走好这一手，棋盘会亮起你的合法落点。")


if __name__ == "__main__":
    unittest.main()
