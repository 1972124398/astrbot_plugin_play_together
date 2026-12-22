"""斗兽棋（Jungle）规则、本地 AI、公开视图与钩子的纯标准库测试。

规则版本 jc-1.0：
* 7 列 × 9 行；红方（human）在下、先手，蓝方（ai）在上、后手。
* 象>狮>虎>豹>狼>狗>猫>鼠；鼠吃象、象不能吃鼠；同级不能互吃。
* 只有鼠能下水；水中鼠不能吃岸上棋子，岸上棋子不能吃水中鼠；
  两只鼠都在水里时可以互吃。
* 狮、虎可沿直线跳过整条河落到对岸第一格；河面路径中有鼠挡路则不能跳。
* 踩进对方陷阱的棋子等级视为 0，可被任意对方棋子吃，且在陷阱中不能吃子。
* 进对方兽穴 / 吃光对方棋子 / 对方无合法步，均获胜；不设和棋。
"""

import asyncio
import copy
import json
import random
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together import jungle_chess as jc
from astrbot_plugin_play_together.game_api import BOARD_GAMES, Game
from astrbot_plugin_play_together.jungle_chess import (
    AI,
    COLS,
    DEN,
    HUMAN,
    INITIAL,
    LABEL,
    RANK,
    ROWS,
    RULES_VERSION,
    SIDES,
    TRAPS,
    VALUE,
    WIN_SCORE,
    JungleChessGame,
    coord,
    is_water,
)

REQUIRED_ALIASES = {"斗兽棋", "兽棋", "动物棋", "jungle chess", "dou shou qi", "jungle"}
PUBLIC_KEYS = {
    "rules_version", "board", "next", "move_count", "last_move", "history", "status",
    "legal_moves", "in_trap", "winning_reason", "piece_counts", "rules", "coordinates",
}
COORDINATES = "ABCDEFG"


async def no_model(*args, **kwargs):
    raise AssertionError("斗兽棋的 AI 必须本地决策，不能请求模型")


class NoRandom:
    """Any attribute access fails: proves a codepath never consumes rng."""

    def __getattr__(self, name):
        raise AssertionError(f"rng must not be touched (accessed {name!r})")


class JungleBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.game = JungleChessGame()
        self.data = self.game.start({}, random.Random(1))
        self.rng = random.Random(7)

    # ---------------------------------------------------------------- builders
    def empty(self):
        return [[None] * COLS for _ in range(ROWS)]

    def board_of(self, *spec):
        """Build a board from ``(side, kind, row, col)`` tuples."""
        board = self.empty()
        for side, kind, r, c in spec:
            board[r][c] = {"side": side, "kind": kind}
        return board

    def state_of(self, *spec, next_turn=HUMAN, status="playing", reason=""):
        data = self.game.start({}, random.Random(1))
        data["board"] = self.board_of(*spec)
        data["next"] = next_turn
        data["status"] = status
        data["winning_reason"] = reason
        return data

    def targets(self, board, side, row, col):
        return {(tr, tc) for fr, fc, tr, tc in self.game.generate_moves(board, side) if (fr, fc) == (row, col)}

    def payload(self, source, target):
        return {"from": list(source), "to": list(target)}

    def pair_text(self, move):
        return coord(*move[:2]), coord(*move[2:])

    def assert_rejected(self, data, payload, keyword, rng=None):
        """advance must explain, not mutate state and not consume rng."""
        rng = rng or self.rng
        before = copy.deepcopy(data)
        rng_state = rng.getstate()
        turn = self.game.advance(data, payload, rng)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.facts)
        self.assertIn(keyword, turn.facts)
        self.assertEqual(data, before)
        self.assertEqual(rng.getstate(), rng_state)
        return turn


# ===========================================================================
# 元数据、初始摆法、棋盘几何
# ===========================================================================
class JungleSetupTests(JungleBase):
    def test_metadata_contract(self):
        game = self.game
        self.assertIsInstance(game, Game)
        self.assertIs(game.category, BOARD_GAMES)
        self.assertEqual(game.name, "斗兽棋")
        self.assertEqual(game.short_name, "斗兽棋")
        self.assertEqual(game.icon, "兽")
        self.assertEqual(len(game.icon), 1)
        self.assertEqual(game.web_script, "games/jungle-chess.js")
        self.assertTrue(isinstance(game.description, str) and game.description.strip())

    def test_aliases_cover_required_terms(self):
        aliases = set(self.game.aliases)
        self.assertTrue(REQUIRED_ALIASES <= aliases, REQUIRED_ALIASES - aliases)
        self.assertTrue(all(isinstance(alias, str) for alias in aliases))
        self.assertIn("jungle_chess", aliases)

    def test_duration_is_between_five_and_fifteen_minutes(self):
        self.assertEqual(self.game.duration, "5–15 分钟")
        numbers = [int(value) for value in re.findall(r"\d+", self.game.duration)]
        self.assertEqual(numbers, [5, 15])

    def test_start_places_sixteen_pieces_eight_each(self):
        board = self.data["board"]
        cells = [cell for row in board for cell in row if cell is not None]
        self.assertEqual(len(cells), 16)
        human = [cell for cell in cells if cell["side"] == HUMAN]
        ai = [cell for cell in cells if cell["side"] == AI]
        self.assertEqual(len(human), 8)
        self.assertEqual(len(ai), 8)
        for side_cells in (human, ai):
            self.assertEqual({cell["kind"] for cell in side_cells}, set(RANK))
        self.assertEqual({cell["side"] for cell in cells}, set(SIDES))

    def test_start_ai_initial_layout(self):
        expected = {
            (0, 0): "lion", (0, 6): "tiger", (1, 1): "dog", (1, 5): "cat",
            (2, 0): "rat", (2, 2): "leopard", (2, 4): "wolf", (2, 6): "elephant",
        }
        board = self.data["board"]
        for r in range(ROWS):
            for c in range(COLS):
                cell = board[r][c]
                if (r, c) in expected:
                    self.assertEqual(cell, {"side": AI, "kind": expected[(r, c)]}, (r, c))
                elif r <= 2:
                    self.assertIsNone(cell, (r, c))

    def test_start_human_initial_layout(self):
        expected = {
            (8, 0): "tiger", (8, 6): "lion", (7, 1): "cat", (7, 5): "dog",
            (6, 0): "elephant", (6, 2): "wolf", (6, 4): "leopard", (6, 6): "rat",
        }
        board = self.data["board"]
        for r in range(ROWS):
            for c in range(COLS):
                cell = board[r][c]
                if (r, c) in expected:
                    self.assertEqual(cell, {"side": HUMAN, "kind": expected[(r, c)]}, (r, c))
                elif r >= 6:
                    self.assertIsNone(cell, (r, c))

    def test_initial_rows_three_to_five_are_empty(self):
        for r in range(3, 6):
            self.assertTrue(all(cell is None for cell in self.data["board"][r]), r)

    def test_start_status_and_empty_history(self):
        self.assertEqual(self.data["next"], HUMAN)
        self.assertEqual(self.data["status"], "playing")
        self.assertEqual(self.data["winning_reason"], "")
        self.assertEqual(self.data["moves"], [])
        self.assertEqual(self.game.public(self.data)["move_count"], 0)

    def test_start_returns_independent_objects(self):
        other = self.game.start({}, random.Random(2))
        self.assertIsNot(self.data["board"], other["board"])
        self.assertIsNot(self.data["board"][0], other["board"][0])
        self.assertIsNot(self.data["board"][0][0], other["board"][0][0])
        self.assertIsNot(self.data["moves"], other["moves"])
        self.data["board"][0][0]["kind"] = "rat"
        self.assertEqual(other["board"][0][0]["kind"], "lion")
        self.assertEqual(INITIAL[0][3], "lion")

    def test_board_geometry_and_water_cells(self):
        water = {(r, c) for r in range(ROWS) for c in range(COLS) if is_water(r, c)}
        expected = {(r, c) for r in (3, 4, 5) for c in (1, 2, 4, 5)}
        self.assertEqual(water, expected)
        self.assertEqual(len(water), 12)
        for r in range(ROWS):
            for c in (0, 3, 6):
                self.assertFalse(is_water(r, c), (r, c))
        self.assertFalse(is_water(-1, 1))
        self.assertFalse(is_water(3, 7))
        self.assertFalse(is_water(9, 0))

    def test_trap_and_den_geometry(self):
        self.assertEqual(DEN[HUMAN], (8, 3))
        self.assertEqual(DEN[AI], (0, 3))
        self.assertEqual(set(TRAPS[HUMAN]), {(8, 2), (8, 4), (7, 3)})
        self.assertEqual(set(TRAPS[AI]), {(0, 2), (0, 4), (1, 3)})
        self.assertEqual(len(TRAPS[HUMAN] | TRAPS[AI]), 6)
        self.assertFalse(TRAPS[HUMAN] & TRAPS[AI])
        for den in DEN.values():
            self.assertNotIn(den, TRAPS[HUMAN] | TRAPS[AI])

    def test_initial_legal_move_counts(self):
        self.assertEqual(len(self.game.legal(self.data["board"], HUMAN)), 24)
        self.assertEqual(len(self.game.legal(self.data["board"], AI)), 24)
        self.assertEqual(len(self.game.generate_moves(self.data["board"], "nobody")), 0)

    def test_initial_legal_moves_are_orthogonal_single_steps(self):
        board = self.data["board"]
        for side in SIDES:
            moves = self.game.generate_moves(board, side)
            self.assertEqual(len({move[:2] for move in moves}), 8, side)
            for fr, fc, tr, tc in moves:
                self.assertEqual(abs(fr - tr) + abs(fc - tc), 1, (fr, fc, tr, tc))
                piece = board[fr][fc]
                self.assertIsNotNone(piece)
                self.assertEqual(piece["side"], side)
                target = board[tr][tc]
                self.assertTrue(target is None or target["side"] != side)
                self.assertNotEqual((tr, tc), DEN[side])

    def test_initial_legal_moves_exclude_water_and_include_known_openings(self):
        moves = set(self.game.generate_moves(self.data["board"], HUMAN))
        for move in ((6, 0, 5, 0), (8, 0, 8, 1), (6, 6, 5, 6), (6, 4, 7, 4), (6, 2, 7, 2)):
            self.assertIn(move, moves)
        # Non-rats may not step into the river; pieces cannot jump before reaching a bank.
        self.assertNotIn((6, 2, 5, 2), moves)
        self.assertNotIn((6, 4, 5, 4), moves)
        self.assertNotIn((8, 0, 7, 1), moves)
        self.assertEqual(len(moves), 24)

    def test_rank_table_and_values(self):
        self.assertEqual(
            RANK,
            {"rat": 1, "cat": 2, "dog": 3, "wolf": 4, "leopard": 5, "tiger": 6, "lion": 7, "elephant": 8},
        )
        self.assertEqual(
            [kind for kind, _rank in sorted(RANK.items(), key=lambda item: item[1])],
            ["rat", "cat", "dog", "wolf", "leopard", "tiger", "lion", "elephant"],
        )
        self.assertEqual(
            LABEL,
            {"rat": "鼠", "cat": "猫", "dog": "狗", "wolf": "狼", "leopard": "豹",
             "tiger": "虎", "lion": "狮", "elephant": "象"},
        )
        self.assertTrue(all(isinstance(value, int) and value > 0 for value in VALUE.values()))
        self.assertEqual(VALUE["elephant"], max(VALUE.values()))

    def test_effective_rank_is_zero_in_enemy_trap(self):
        lion = {"side": HUMAN, "kind": "lion"}
        elephant = {"side": AI, "kind": "elephant"}
        # Human pieces standing in the AI traps (0,2), (0,4), (1,3).
        for r, c in TRAPS[AI]:
            self.assertEqual(self.game.effective_rank(lion, r, c), 0, (r, c))
            self.assertTrue(self.game.debuffed(lion, r, c))
        # AI pieces standing in the human traps (8,2), (8,4), (7,3).
        for r, c in TRAPS[HUMAN]:
            self.assertEqual(self.game.effective_rank(elephant, r, c), 0, (r, c))
            self.assertTrue(self.game.debuffed(elephant, r, c))

    def test_own_trap_and_normal_squares_keep_rank(self):
        lion = {"side": HUMAN, "kind": "lion"}
        for r, c in TRAPS[HUMAN]:
            self.assertEqual(self.game.effective_rank(lion, r, c), 7, (r, c))
            self.assertFalse(self.game.debuffed(lion, r, c))
        self.assertEqual(self.game.effective_rank(lion, 4, 3), 7)
        self.assertEqual(self.game.effective_rank(lion, 0, 1), 7)
        self.assertEqual(self.game.effective_rank(None, 0, 2), 0)
        self.assertFalse(self.game.debuffed(None, 0, 2))

    def test_leaving_enemy_trap_restores_rank_and_capture_power(self):
        board = self.board_of((HUMAN, "lion", 0, 2), (AI, "dog", 0, 1))
        lion = board[0][2]
        self.assertEqual(self.game.effective_rank(lion, 0, 2), 0)
        self.assertFalse(self.game.can_capture(board, 0, 2, 0, 1))  # trapped lion cannot take the dog
        moved = self.game.moved(board, (0, 2, 1, 2))
        self.assertEqual(self.game.effective_rank(moved[1][2], 1, 2), 7)
        moved[1][1] = {"side": AI, "kind": "dog"}
        self.assertTrue(self.game.can_capture(moved, 1, 2, 1, 1))

    def test_trap_owner_matches_traps_and_dens(self):
        for r in range(ROWS):
            for c in range(COLS):
                owner = jc.TRAP_OWNER[r][c]
                if owner is None:
                    self.assertNotIn((r, c), TRAPS[HUMAN] | TRAPS[AI], (r, c))
                else:
                    self.assertIn((r, c), TRAPS[owner], (r, c))
        for side in SIDES:
            for r, c in TRAPS[side]:
                self.assertEqual(jc.TRAP_OWNER[r][c], side)
        self.assertIsNone(jc.TRAP_OWNER[8][3])
        self.assertIsNone(jc.TRAP_OWNER[0][3])


# ===========================================================================
# 基本走法、等级、陷阱
# ===========================================================================
class JungleMovementTests(JungleBase):
    def test_orthogonal_neighbours_only_no_diagonals(self):
        board = self.board_of((HUMAN, "lion", 4, 3))
        # (4,3) is the central land bridge: normal steps plus both horizontal river jumps.
        self.assertEqual(self.targets(board, HUMAN, 4, 3), {(3, 3), (5, 3), (4, 0), (4, 6)})
        board = self.board_of((HUMAN, "wolf", 2, 2))
        self.assertEqual(self.targets(board, HUMAN, 2, 2), {(1, 2), (2, 1), (2, 3)})
        self.assertNotIn((3, 3), self.targets(board, HUMAN, 2, 2))
        self.assertNotIn((3, 2), self.targets(board, HUMAN, 2, 2))  # water

    def test_corner_pieces_have_two_moves(self):
        board = self.board_of((HUMAN, "cat", 0, 0), (AI, "cat", 8, 6))
        self.assertEqual(self.targets(board, HUMAN, 0, 0), {(0, 1), (1, 0)})
        self.assertEqual(self.targets(board, AI, 8, 6), {(8, 5), (7, 6)})
        board = self.board_of((HUMAN, "cat", 0, 6), (AI, "cat", 8, 0))
        self.assertEqual(self.targets(board, HUMAN, 0, 6), {(0, 5), (1, 6)})
        self.assertEqual(self.targets(board, AI, 8, 0), {(8, 1), (7, 0)})

    def test_cannot_land_on_or_capture_own_piece(self):
        board = self.board_of((HUMAN, "lion", 4, 3), (HUMAN, "cat", 5, 3), (HUMAN, "rat", 3, 3))
        targets = self.targets(board, HUMAN, 4, 3)
        self.assertNotIn((3, 3), targets)
        self.assertNotIn((5, 3), targets)
        # Both land neighbours are friendly; only the two horizontal river jumps remain.
        self.assertEqual(targets, {(4, 0), (4, 6)})

    def test_cannot_enter_own_den_for_human(self):
        board = self.board_of((HUMAN, "rat", 7, 3), (HUMAN, "lion", 8, 2), (HUMAN, "cat", 8, 4))
        self.assertNotIn((8, 3), self.targets(board, HUMAN, 7, 3))
        self.assertNotIn((8, 3), self.targets(board, HUMAN, 8, 2))
        self.assertNotIn((8, 3), self.targets(board, HUMAN, 8, 4))

    def test_cannot_enter_own_den_for_ai(self):
        board = self.board_of((AI, "rat", 1, 3), (AI, "lion", 0, 2), (AI, "cat", 0, 4))
        self.assertNotIn((0, 3), self.targets(board, AI, 1, 3))
        self.assertNotIn((0, 3), self.targets(board, AI, 0, 2))
        self.assertNotIn((0, 3), self.targets(board, AI, 0, 4))

    def test_higher_rank_captures_lower_rank(self):
        for attacker, victim in (("elephant", "lion"), ("lion", "tiger"), ("tiger", "leopard"),
                                 ("leopard", "wolf"), ("wolf", "dog"), ("dog", "cat"), ("cat", "rat")):
            with self.subTest(attacker=attacker, victim=victim):
                board = self.board_of((HUMAN, attacker, 2, 2), (AI, victim, 2, 3))
                self.assertIn((2, 3), self.targets(board, HUMAN, 2, 2))
                self.assertTrue(self.game.can_capture(board, 2, 2, 2, 3))

    def test_lower_rank_cannot_capture_higher_rank(self):
        for attacker, victim in (("rat", "cat"), ("cat", "dog"), ("dog", "wolf"),
                                 ("wolf", "leopard"), ("leopard", "tiger"), ("tiger", "lion"), ("lion", "elephant")):
            with self.subTest(attacker=attacker, victim=victim):
                board = self.board_of((HUMAN, attacker, 2, 2), (AI, victim, 2, 3))
                self.assertNotIn((2, 3), self.targets(board, HUMAN, 2, 2))
                self.assertFalse(self.game.can_capture(board, 2, 2, 2, 3))

    def test_equal_ranks_cannot_capture_each_other(self):
        for kind in RANK:
            with self.subTest(kind=kind):
                board = self.board_of((HUMAN, kind, 2, 2), (AI, kind, 2, 3))
                self.assertNotIn((2, 3), self.targets(board, HUMAN, 2, 2))
                self.assertFalse(self.game.can_capture(board, 2, 2, 2, 3))
                self.assertNotIn((2, 2), self.targets(board, AI, 2, 3))

    def test_rat_can_capture_elephant_on_land(self):
        board = self.board_of((HUMAN, "rat", 2, 2), (AI, "elephant", 2, 3))
        self.assertIn((2, 3), self.targets(board, HUMAN, 2, 2))
        self.assertTrue(self.game.can_capture(board, 2, 2, 2, 3))
        board = self.board_of((AI, "rat", 2, 3), (HUMAN, "elephant", 2, 2))
        self.assertIn((2, 2), self.targets(board, AI, 2, 3))
        self.assertTrue(self.game.can_capture(board, 2, 3, 2, 2))

    def test_elephant_cannot_capture_rat_on_land(self):
        board = self.board_of((HUMAN, "elephant", 2, 2), (AI, "rat", 2, 3))
        self.assertNotIn((2, 3), self.targets(board, HUMAN, 2, 2))
        self.assertFalse(self.game.can_capture(board, 2, 2, 2, 3))
        board = self.board_of((AI, "elephant", 2, 3), (HUMAN, "rat", 2, 2))
        self.assertNotIn((2, 2), self.targets(board, AI, 2, 3))

    def test_trapped_enemy_lion_is_capturable_by_cat(self):
        board = self.board_of((HUMAN, "lion", 0, 2), (AI, "cat", 0, 1))
        self.assertIn((0, 2), self.targets(board, AI, 0, 1))
        self.assertTrue(self.game.can_capture(board, 0, 1, 0, 2))

    def test_trapped_enemy_elephant_is_capturable_by_rat(self):
        board = self.board_of((AI, "rat", 0, 1), (HUMAN, "elephant", 0, 2))
        self.assertIn((0, 2), self.targets(board, AI, 0, 1))
        self.assertTrue(self.game.can_capture(board, 0, 1, 0, 2))
        board = self.board_of((HUMAN, "rat", 8, 1), (AI, "elephant", 8, 2))
        self.assertIn((8, 2), self.targets(board, HUMAN, 8, 1))
        self.assertTrue(self.game.can_capture(board, 8, 1, 8, 2))

    def test_any_enemy_can_capture_a_piece_in_its_trap(self):
        for attacker in ("rat", "cat", "dog", "wolf", "leopard", "tiger", "lion", "elephant"):
            with self.subTest(attacker=attacker):
                # Human lion (rank 7) is stuck in the AI trap at (0,2).
                board = self.board_of((HUMAN, "lion", 0, 2), (AI, attacker, 0, 1))
                self.assertIn((0, 2), self.targets(board, AI, 0, 1))
        # A trapped enemy rat can be taken by an elephant too.
        board = self.board_of((HUMAN, "rat", 1, 3), (AI, "elephant", 1, 2))
        self.assertIn((1, 3), self.targets(board, AI, 1, 2))

    def test_trapped_piece_cannot_capture_even_a_weaker_enemy(self):
        board = self.board_of((HUMAN, "wolf", 0, 2), (AI, "dog", 0, 1))
        self.assertEqual(self.game.effective_rank(board[0][2], 0, 2), 0)
        self.assertNotIn((0, 1), self.targets(board, HUMAN, 0, 2))
        self.assertFalse(self.game.can_capture(board, 0, 2, 0, 1))

    def test_trapped_piece_can_still_move_to_empty_squares(self):
        board = self.board_of((HUMAN, "wolf", 0, 2))
        targets = self.targets(board, HUMAN, 0, 2)
        self.assertEqual(targets, {(0, 1), (1, 2), (0, 3)})  # (0,3) is the AI den: entering it wins
        board = self.board_of((AI, "wolf", 8, 4))
        self.assertEqual(self.targets(board, AI, 8, 4), {(8, 3), (8, 5), (7, 4)})  # (8,3) is the human den

    def test_own_trap_does_not_weaken_attack_or_defence(self):
        # Human lion standing in its own trap (8,2) keeps rank 7 and may take an AI wolf.
        board = self.board_of((HUMAN, "lion", 8, 2), (AI, "wolf", 8, 1))
        self.assertEqual(self.game.effective_rank(board[8][2], 8, 2), 7)
        self.assertIn((8, 1), self.targets(board, HUMAN, 8, 2))
        # AI wolf stepping onto the human trap at (8,2) becomes rank 0 and a human dog can eat it.
        board = self.board_of((AI, "wolf", 8, 2), (HUMAN, "dog", 8, 1))
        self.assertEqual(self.game.effective_rank(board[8][2], 8, 2), 0)
        self.assertIn((8, 2), self.targets(board, HUMAN, 8, 1))

    def test_trapped_attacker_rejection_message_mentions_trap(self):
        data = self.state_of((HUMAN, "wolf", 0, 2), (AI, "dog", 0, 1), (HUMAN, "cat", 8, 6), (AI, "elephant", 2, 6))
        self.assert_rejected(data, self.payload((0, 2), (0, 1)), "陷阱")


# ===========================================================================
# 河流、鼠、狮虎跳河
# ===========================================================================
class JungleWaterJumpTests(JungleBase):
    def test_only_rat_can_enter_water(self):
        for kind in ("cat", "dog", "wolf", "leopard", "tiger", "lion", "elephant"):
            with self.subTest(kind=kind):
                board = self.board_of((HUMAN, kind, 2, 1))  # land just above the river at (3,1)
                self.assertNotIn((3, 1), self.targets(board, HUMAN, 2, 1))
                board = self.board_of((AI, kind, 5, 0))  # land beside the river at (5,1)
                self.assertNotIn((5, 1), self.targets(board, AI, 5, 0))

    def test_rat_can_enter_water_and_leave_it(self):
        board = self.board_of((HUMAN, "rat", 5, 0))
        self.assertIn((5, 1), self.targets(board, HUMAN, 5, 0))
        board = self.board_of((HUMAN, "rat", 4, 1))  # in the river
        targets = self.targets(board, HUMAN, 4, 1)
        self.assertEqual(targets, {(4, 0), (3, 1), (5, 1), (4, 2)})
        board = self.board_of((HUMAN, "rat", 2, 1))
        self.assertIn((3, 1), self.targets(board, HUMAN, 2, 1))

    def test_rat_in_water_moves_between_water_cells(self):
        board = self.board_of((AI, "rat", 4, 2))
        self.assertEqual(self.targets(board, AI, 4, 2), {(3, 2), (5, 2), (4, 1), (4, 3)})
        board = self.board_of((HUMAN, "rat", 3, 4))
        targets = self.targets(board, HUMAN, 3, 4)
        self.assertIn((3, 5), targets)
        self.assertIn((4, 4), targets)
        self.assertIn((3, 3), targets)
        self.assertNotIn((3, 6), targets)

    def test_water_rat_cannot_capture_on_land(self):
        board = self.board_of((HUMAN, "rat", 3, 1), (AI, "cat", 3, 0), (AI, "elephant", 2, 1))
        targets = self.targets(board, HUMAN, 3, 1)
        self.assertNotIn((3, 0), targets)
        self.assertNotIn((2, 1), targets)
        self.assertFalse(self.game.can_capture(board, 3, 1, 3, 0))
        self.assertFalse(self.game.can_capture(board, 3, 1, 2, 1))

    def test_land_piece_cannot_capture_water_rat(self):
        board = self.board_of((HUMAN, "cat", 3, 0), (AI, "rat", 3, 1))
        self.assertNotIn((3, 1), self.targets(board, HUMAN, 3, 0))
        self.assertFalse(self.game.can_capture(board, 3, 0, 3, 1))
        board = self.board_of((HUMAN, "elephant", 2, 1), (AI, "rat", 3, 1))
        self.assertNotIn((3, 1), self.targets(board, HUMAN, 2, 1))
        board = self.board_of((AI, "lion", 5, 0), (HUMAN, "rat", 5, 1))
        self.assertNotIn((5, 1), self.targets(board, AI, 5, 0))

    def test_land_rat_cannot_capture_water_rat(self):
        board = self.board_of((HUMAN, "rat", 3, 0), (AI, "rat", 3, 1))
        self.assertNotIn((3, 1), self.targets(board, HUMAN, 3, 0))
        self.assertFalse(self.game.can_capture(board, 3, 0, 3, 1))
        board = self.board_of((AI, "rat", 4, 0), (HUMAN, "rat", 4, 1))
        self.assertNotIn((4, 1), self.targets(board, AI, 4, 0))

    def test_two_rats_in_water_can_capture_each_other(self):
        board = self.board_of((HUMAN, "rat", 3, 1), (AI, "rat", 3, 2))
        self.assertIn((3, 2), self.targets(board, HUMAN, 3, 1))
        self.assertTrue(self.game.can_capture(board, 3, 1, 3, 2))
        self.assertIn((3, 1), self.targets(board, AI, 3, 2))
        self.assertTrue(self.game.can_capture(board, 3, 2, 3, 1))

    def test_land_rats_do_not_capture_each_other(self):
        board = self.board_of((HUMAN, "rat", 2, 2), (AI, "rat", 2, 3))
        self.assertNotIn((2, 3), self.targets(board, HUMAN, 2, 2))
        self.assertFalse(self.game.can_capture(board, 2, 2, 2, 3))

    def test_water_rat_cannot_take_a_lower_ranked_land_piece(self):
        # Even a lower-ranked enemy on land is safe from a rat still in the water.
        board = self.board_of((HUMAN, "rat", 3, 1), (AI, "cat", 3, 0))
        self.assertFalse(self.game.can_capture(board, 3, 1, 3, 0))
        self.assertNotIn((3, 0), self.targets(board, HUMAN, 3, 1))

    # ------------------------------------------------------------------ jumps
    def test_tiger_jumps_vertically_across_river(self):
        board = self.board_of((HUMAN, "tiger", 2, 1))
        targets = self.targets(board, HUMAN, 2, 1)
        self.assertIn((6, 1), targets)
        self.assertEqual(targets, {(1, 1), (2, 0), (2, 2), (6, 1)})
        for river in ((3, 1), (4, 1), (5, 1)):
            self.assertNotIn(river, targets)

    def test_tiger_jumps_upward_across_river(self):
        board = self.board_of((HUMAN, "tiger", 6, 1))
        targets = self.targets(board, HUMAN, 6, 1)
        self.assertIn((2, 1), targets)
        self.assertEqual(targets, {(7, 1), (6, 0), (6, 2), (2, 1)})

    def test_lion_jumps_horizontally_across_left_river(self):
        board = self.board_of((HUMAN, "lion", 4, 0))
        targets = self.targets(board, HUMAN, 4, 0)
        self.assertIn((4, 3), targets)
        self.assertEqual(targets, {(3, 0), (5, 0), (4, 3)})
        self.assertNotIn((4, 1), targets)
        self.assertNotIn((4, 2), targets)

    def test_lion_jumps_horizontally_across_right_river(self):
        board = self.board_of((HUMAN, "lion", 4, 3))
        targets = self.targets(board, HUMAN, 4, 3)
        self.assertEqual(targets, {(3, 3), (5, 3), (4, 0), (4, 6)})
        board = self.board_of((AI, "lion", 4, 6))
        self.assertEqual(self.targets(board, AI, 4, 6), {(3, 6), (5, 6), (4, 3)})

    def test_rat_in_water_blocks_vertical_jump(self):
        for r in (3, 4, 5):
            for blocker in (HUMAN, AI):
                with self.subTest(r=r, blocker=blocker):
                    board = self.board_of((HUMAN, "tiger", 2, 1), (blocker, "rat", r, 1))
                    self.assertNotIn((6, 1), self.targets(board, HUMAN, 2, 1))
        # A rat on the far bank or on land does not block the jump.
        board = self.board_of((HUMAN, "tiger", 2, 1), (AI, "rat", 6, 1))
        self.assertIn((6, 1), self.targets(board, HUMAN, 2, 1))
        board = self.board_of((HUMAN, "tiger", 2, 1), (AI, "rat", 1, 1))
        self.assertIn((6, 1), self.targets(board, HUMAN, 2, 1))

    def test_rat_in_water_blocks_horizontal_jump(self):
        for c in (1, 2):
            for blocker in (HUMAN, AI):
                with self.subTest(c=c, blocker=blocker):
                    board = self.board_of((HUMAN, "lion", 4, 0), (blocker, "rat", 4, c))
                    self.assertNotIn((4, 3), self.targets(board, HUMAN, 4, 0))
        for c in (4, 5):
            with self.subTest(c=c):
                board = self.board_of((HUMAN, "lion", 4, 3), (AI, "rat", 4, c))
                self.assertNotIn((4, 6), self.targets(board, HUMAN, 4, 3))
        board = self.board_of((HUMAN, "lion", 4, 0), (AI, "rat", 4, 3))
        self.assertIn((4, 3), self.targets(board, HUMAN, 4, 0))

    def test_jump_lands_on_and_captures_weaker_piece(self):
        board = self.board_of((HUMAN, "lion", 4, 0), (AI, "wolf", 4, 3))
        self.assertIn((4, 3), self.targets(board, HUMAN, 4, 0))
        self.assertTrue(self.game.can_capture(board, 4, 0, 4, 3))
        board = self.board_of((HUMAN, "tiger", 2, 1), (AI, "dog", 6, 1))
        self.assertIn((6, 1), self.targets(board, HUMAN, 2, 1))

    def test_jump_cannot_capture_stronger_piece(self):
        board = self.board_of((HUMAN, "lion", 4, 0), (AI, "elephant", 4, 3))
        self.assertNotIn((4, 3), self.targets(board, HUMAN, 4, 0))
        self.assertFalse(self.game.can_capture(board, 4, 0, 4, 3))
        board = self.board_of((HUMAN, "tiger", 2, 1), (AI, "lion", 6, 1))
        self.assertNotIn((6, 1), self.targets(board, HUMAN, 2, 1))

    def test_jump_can_capture_rat_landing_on_bank(self):
        board = self.board_of((HUMAN, "lion", 4, 0), (AI, "rat", 4, 3))
        self.assertIn((4, 3), self.targets(board, HUMAN, 4, 0))
        self.assertTrue(self.game.can_capture(board, 4, 0, 4, 3))
        # The rat on the landing square is a target, not a blocker on the path.
        # A stronger piece on the landing square is still protected by its rank.
        board = self.board_of((HUMAN, "tiger", 2, 1), (AI, "elephant", 6, 1))
        self.assertNotIn((6, 1), self.targets(board, HUMAN, 2, 1))

    def test_jump_cannot_land_on_own_piece_water_or_beyond_bank(self):
        board = self.board_of((HUMAN, "lion", 4, 0), (HUMAN, "cat", 4, 3))
        self.assertNotIn((4, 3), self.targets(board, HUMAN, 4, 0))
        for target in ((4, 1), (4, 2), (4, 4), (4, 5), (4, 6)):
            self.assertNotIn(target, self.targets(board, HUMAN, 4, 0))
        board = self.board_of((HUMAN, "tiger", 2, 1), (HUMAN, "cat", 6, 1))
        self.assertNotIn((6, 1), self.targets(board, HUMAN, 2, 1))

    def test_jump_over_land_is_not_a_jump(self):
        board = self.board_of((HUMAN, "tiger", 2, 0))
        targets = self.targets(board, HUMAN, 2, 0)
        self.assertNotIn((6, 0), targets)
        self.assertEqual(targets, {(1, 0), (2, 1), (3, 0)})
        board = self.board_of((HUMAN, "leopard", 2, 1))
        self.assertNotIn((6, 1), self.targets(board, HUMAN, 2, 1))
        board = self.board_of((HUMAN, "elephant", 2, 1))
        self.assertNotIn((6, 1), self.targets(board, HUMAN, 2, 1))

    def test_jump_only_across_full_river(self):
        board = self.board_of((HUMAN, "tiger", 2, 2))
        self.assertIn((6, 2), self.targets(board, HUMAN, 2, 2))
        # A tiger on the middle river bank at (5,0) jumps the two-cell-wide river to (5,3).
        board = self.board_of((HUMAN, "tiger", 5, 0))
        self.assertIn((5, 3), self.targets(board, HUMAN, 5, 0))
        self.assertNotIn((5, 1), self.targets(board, HUMAN, 5, 0))
        self.assertNotIn((5, 2), self.targets(board, HUMAN, 5, 0))

    def test_jump_not_available_to_other_kinds(self):
        for kind in ("rat", "cat", "dog", "wolf", "leopard"):
            with self.subTest(kind=kind):
                board = self.board_of((HUMAN, kind, 2, 1))
                self.assertNotIn((6, 1), self.targets(board, HUMAN, 2, 1))
                board = self.board_of((HUMAN, kind, 4, 0))
                self.assertNotIn((4, 3), self.targets(board, HUMAN, 4, 0))
        board = self.board_of((HUMAN, "rat", 2, 1))
        # The rat may swim instead, one square at a time.
        self.assertIn((3, 1), self.targets(board, HUMAN, 2, 1))


# ===========================================================================
# 胜负判定
# ===========================================================================
class JungleOutcomeTests(JungleBase):
    def test_human_enters_ai_den_and_wins(self):
        data = self.state_of((HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6))
        turn = self.game.advance(data, self.payload((1, 3), (0, 3)), self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["winning_reason"], "den")
        self.assertEqual(data["next"], AI)
        self.assertEqual(turn.feeling, "impressed")
        self.assertIn("兽穴", turn.facts)
        self.assertIn("赢", turn.facts)
        self.assertEqual(data["board"][0][3], {"side": HUMAN, "kind": "lion"})
        self.assertIsNone(data["board"][1][3])
        self.assertEqual(data["moves"][-1]["from"], [1, 3])
        self.assertEqual(data["moves"][-1]["to"], [0, 3])
        self.assertIsNone(data["moves"][-1]["captured"])

    def test_ai_enters_human_den_and_wins(self):
        data = self.state_of((AI, "elephant", 8, 4), (HUMAN, "cat", 8, 6), (HUMAN, "rat", 6, 6), next_turn=AI)
        turn = asyncio.run(self.game.ai_turn(data, random.Random(5), no_model))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["winning_reason"], "den")
        self.assertEqual(data["next"], HUMAN)
        self.assertIn("兽穴", turn.facts)
        self.assertIn("赢", turn.facts)
        last = data["moves"][-1]
        self.assertEqual(last["side"], AI)
        self.assertEqual(last["from"] + last["to"], [8, 4, 8, 3])
        self.assertEqual(data["board"][8][3], {"side": AI, "kind": "elephant"})

    def test_rat_can_win_by_entering_den(self):
        data = self.state_of((HUMAN, "rat", 1, 3), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6))
        turn = self.game.advance(data, self.payload((1, 3), (0, 3)), self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["winning_reason"], "den")
        # The rat may also enter the AI den from a trap cell next to it: (0,2) -> (0,3).
        data = self.state_of((HUMAN, "rat", 0, 2), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6),
                             (AI, "cat", 0, 5))
        turn = self.game.advance(data, self.payload((0, 2), (0, 3)), self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["winning_reason"], "den")

    def test_human_wins_by_capturing_last_ai_piece(self):
        data = self.state_of((HUMAN, "lion", 2, 2), (AI, "rat", 2, 3))
        turn = self.game.advance(data, self.payload((2, 2), (2, 3)), self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["winning_reason"], "capture_all")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], AI)
        self.assertEqual(data["moves"][-1]["captured"], "rat")
        self.assertIsNone(data["board"][2][2])
        self.assertEqual(data["board"][2][3], {"side": HUMAN, "kind": "lion"})
        self.assertIn("吃光", turn.facts)

    def test_ai_wins_by_capturing_last_human_piece(self):
        data = self.state_of((AI, "lion", 2, 2), (HUMAN, "cat", 2, 3), next_turn=AI)
        turn = asyncio.run(self.game.ai_turn(data, random.Random(5), no_model))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["winning_reason"], "capture_all")
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["moves"][-1]["from"] + data["moves"][-1]["to"], [2, 2, 2, 3])
        self.assertEqual(data["moves"][-1]["captured"], "cat")
        self.assertEqual(data["status"], "bot_won")

    def test_human_wins_when_ai_has_no_legal_moves_after_the_move(self):
        # AI elephant at (2,1) is boxed in by human rats and the river: no legal move.
        data = self.state_of((AI, "elephant", 2, 1), (HUMAN, "rat", 1, 1), (HUMAN, "rat", 2, 0),
                             (HUMAN, "rat", 2, 2), (HUMAN, "cat", 8, 6))
        self.assertEqual(self.game.legal(data["board"], AI), [])
        turn = self.game.advance(data, self.payload((8, 6), (8, 5)), self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["winning_reason"], "no_moves")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], AI)
        self.assertIn("走法", turn.facts)

    def test_ai_turn_without_legal_moves_gives_human_win(self):
        data = self.state_of((AI, "elephant", 2, 1), (HUMAN, "rat", 1, 1), (HUMAN, "rat", 2, 0),
                             (HUMAN, "rat", 2, 2), next_turn=AI)
        before = copy.deepcopy(data)
        turn = asyncio.run(self.game.ai_turn(data, None, no_model))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["winning_reason"], "no_moves")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], AI)
        self.assertEqual(data["moves"], [])
        self.assertEqual(data["board"], before["board"])
        self.assertIn("赢", turn.facts)

    def test_human_without_legal_moves_loses_when_submitting(self):
        # Human elephant at (6,1) cannot enter water and cannot capture the AI rats boxing it in.
        data = self.state_of((HUMAN, "elephant", 6, 1), (AI, "rat", 6, 0), (AI, "rat", 6, 2),
                             (AI, "rat", 7, 1))
        self.assertEqual(self.game.legal(data["board"], HUMAN), [])
        before_board = copy.deepcopy(data["board"])
        turn = self.game.advance(data, self.payload((6, 1), (6, 0)), self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["winning_reason"], "no_moves")
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["board"], before_board)
        self.assertEqual(data["moves"], [])
        self.assertIn("走法", turn.facts)
        self.assertIn("赢", turn.facts)

    def test_ai_move_leaving_human_without_moves_wins_by_stalemate(self):
        # Human elephant at (6,1) is blocked by AI elephants (equal rank, cannot be captured).
        # AI must keep the blockade and can win by moving its spare cat; a rat capture is impossible.
        data = self.state_of((HUMAN, "elephant", 6, 1), (AI, "elephant", 6, 0), (AI, "elephant", 6, 2),
                             (AI, "elephant", 7, 1), (AI, "cat", 2, 5), next_turn=AI)
        self.assertEqual(self.game.legal(data["board"], HUMAN), [])
        turn = asyncio.run(self.game.ai_turn(data, random.Random(5), no_model))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["winning_reason"], "no_moves")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(len(data["moves"]), 1)
        self.assertEqual(data["moves"][0]["side"], AI)
        self.assertEqual(data["moves"][0]["kind"], "cat")
        self.assertEqual(self.game.legal(data["board"], HUMAN), [])
        self.assertIn("走法", turn.facts)

    def test_den_entry_has_priority_over_capture_all(self):
        # White-box: place() resolves a move to the enemy den before checking capture_all.
        # (In legal play a den can never hold a capturable piece: every square next to a
        # den is an enemy trap, and a trapped piece has rank 0 so it cannot capture.)
        data = self.state_of((HUMAN, "lion", 1, 3), (AI, "rat", 0, 3))
        turn = self.game.place(data, (1, 3, 0, 3), HUMAN)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["winning_reason"], "den")
        self.assertEqual(data["moves"][-1]["captured"], "rat")

    def test_winning_reason_remains_empty_while_playing(self):
        data = self.state_of((HUMAN, "lion", 4, 3), (AI, "cat", 0, 0), (HUMAN, "cat", 8, 6), (AI, "dog", 2, 5))
        before = copy.deepcopy(data)
        turn = self.game.advance(data, self.payload((4, 3), (3, 3)), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(data["winning_reason"], "")
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["next"], AI)
        self.assertNotEqual(data["board"], before["board"])

    def test_no_forced_capture_required(self):
        # A legal quiet move must always be accepted even when a capture is available.
        data = self.state_of((HUMAN, "lion", 2, 2), (AI, "cat", 2, 3), (HUMAN, "cat", 8, 6), (AI, "dog", 0, 5))
        turn = self.game.advance(data, self.payload((2, 2), (1, 2)), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], AI)
        self.assertIsNone(data["moves"][-1]["captured"])


# ===========================================================================
# 输入校验
# ===========================================================================
class JungleInputTests(JungleBase):
    def test_parse_move_accepts_required_shapes(self):
        expected = (6, 0, 5, 0)
        payloads = [
            '{"from":[6,0],"to":[5,0]}',
            '{"from":{"row":6,"col":0},"to":{"row":5,"col":0}}',
            '{"action":"move","from":[6,0],"to":[5,0]}',
            '{"action":"move","from":{"row":6,"col":0},"to":{"row":5,"col":0}}',
            {"from": [6, 0], "to": [5, 0]},
            {"from": {"row": 6, "col": 0}, "to": {"row": 5, "col": 0}},
            {"from": (6, 0), "to": (5, 0)},
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                self.assertEqual(self.game.parse_move(payload), expected)

    def test_parse_move_accepts_edges_of_the_board(self):
        self.assertEqual(self.game.parse_move('{"from":[0,0],"to":[1,0]}'), (0, 0, 1, 0))
        self.assertEqual(self.game.parse_move('{"from":[8,6],"to":[7,6]}'), (8, 6, 7, 6))
        self.assertEqual(self.game.parse_move('{"from":[0,6],"to":[0,5]}'), (0, 6, 0, 5))

    def test_parse_move_rejects_coordinate_strings_and_non_objects(self):
        rejected = [
            "garbage", "", "[]", "null", "123", '"A7"', '"A7-A6"', "A7 A6",
            "{}", "true", 12, 1.5, None, ["from", "to"], ("from", "to"), True,
            '{"from":"A7","to":"A6"}',
            '{"from":"(6,0)","to":"(5,0)"}',
            '{"from":"6,0","to":"5,0"}',
            {"from": "A7", "to": "A6"},
            {"from": [6, 0], "to": "A6"},
            {"from": None, "to": [5, 0]},
            {"from": [6, 0], "to": None},
        ]
        for payload in rejected:
            with self.subTest(payload=payload):
                self.assertIsNone(self.game.parse_move(payload))

    def test_parse_move_rejects_missing_and_extra_keys(self):
        rejected = [
            {"from": [6, 0]},
            {"to": [5, 0]},
            {"from": [6, 0], "to": [5, 0], "extra": 1},
            {"from": [6, 0], "to": [5, 0], "action": "move", "extra": 1},
            {"action": "move", "from": [6, 0]},
            {"from": {"r": 6, "c": 0}, "to": {"row": 5, "col": 0}},
            {"from": {"row": 6, "col": 0, "x": 1}, "to": {"row": 5, "col": 0}},
            {"from": {"row": 6}, "to": {"row": 5, "col": 0}},
            {"from": [6, 0, 1], "to": [5, 0]},
            {"from": [6], "to": [5, 0]},
        ]
        for payload in rejected:
            with self.subTest(payload=payload):
                self.assertIsNone(self.game.parse_move(payload))

    def test_parse_move_rejects_other_action_values(self):
        for action in ("hint", "pass", "MOVE", "Move", "resign", "", None, 1, True, ["move"]):
            with self.subTest(action=action):
                payload = {"action": action, "from": [6, 0], "to": [5, 0]}
                self.assertIsNone(self.game.parse_move(payload))
        self.assertEqual(
            self.game.parse_move({"action": "move", "from": [6, 0], "to": [5, 0]}),
            (6, 0, 5, 0),
        )

    def test_parse_move_rejects_bool_float_and_out_of_range_coordinates(self):
        rejected = [
            {"from": [True, 0], "to": [5, 0]},
            {"from": [6, 0], "to": [False, 0]},
            {"from": [6.0, 0], "to": [5, 0]},
            {"from": [6, 0], "to": [5.0, 0]},
            {"from": [6, 0], "to": [5, 0.0]},
            {"from": [-1, 0], "to": [5, 0]},
            {"from": [9, 0], "to": [5, 0]},
            {"from": [6, -1], "to": [5, 0]},
            {"from": [6, 0], "to": [5, 7]},
            {"from": [6, 0], "to": [9, 0]},
            {"from": [0, 7], "to": [0, 6]},
            {"from": {"row": True, "col": 0}, "to": {"row": 5, "col": 0}},
            {"from": {"row": 6.0, "col": 0}, "to": {"row": 5, "col": 0}},
            {"from": {"row": 6, "col": "0"}, "to": {"row": 5, "col": 0}},
            '{"from":[true,0],"to":[5,0]}',
            '{"from":[6,0],"to":[5,0.5]}',
            '{"from":[NaN,0],"to":[5,0]}',
            '{"from":[Infinity,0],"to":[5,0]}',
            '{"from":[6,0],"to":[-1,0]}',
        ]
        for payload in rejected:
            with self.subTest(payload=payload):
                self.assertIsNone(self.game.parse_move(payload))

    def test_advance_accepts_json_string_and_dict_coordinate_shapes(self):
        payloads = [
            '{"from":[6,0],"to":[5,0]}',
            '{"from":{"row":6,"col":0},"to":{"row":5,"col":0}}',
            '{"action":"move","from":[6,0],"to":[5,0]}',
            {"from": [6, 0], "to": [5, 0]},
            {"from": {"row": 6, "col": 0}, "to": {"row": 5, "col": 0}},
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                data = self.game.start({}, random.Random(1))
                turn = self.game.advance(data, payload, random.Random(3))
                self.assertFalse(turn.finished)
                self.assertEqual(data["next"], AI)
                self.assertEqual(data["moves"][-1]["from"], [6, 0])
                self.assertEqual(data["moves"][-1]["to"], [5, 0])
                self.assertEqual(data["board"][5][0], {"side": HUMAN, "kind": "elephant"})
                self.assertIsNone(data["board"][6][0])

    def test_advance_valid_move_records_turn_and_message(self):
        before = copy.deepcopy(self.data)
        turn = self.game.advance(self.data, '{"from":[6,0],"to":[5,0]}', self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertTrue(turn.generated)
        self.assertIn("象从 A7 到 A6", turn.facts)
        self.assertIn("轮到", turn.facts)
        self.assertEqual(self.data["moves"],
                         [{"from": [6, 0], "to": [5, 0], "side": HUMAN, "kind": "elephant",
                           "captured": None, "jump": False}])
        self.assertEqual(self.data["next"], AI)
        self.assertEqual(self.data["status"], "playing")
        self.assertNotEqual(self.data["board"], before["board"])

    def test_advance_capture_updates_board_and_record(self):
        data = self.state_of((HUMAN, "lion", 2, 2), (AI, "wolf", 2, 3), (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6))
        turn = self.game.advance(data, self.payload((2, 2), (2, 3)), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["moves"][-1],
                         {"from": [2, 2], "to": [2, 3], "side": HUMAN, "kind": "lion",
                          "captured": "wolf", "jump": False})
        self.assertEqual(data["board"][2][3], {"side": HUMAN, "kind": "lion"})
        self.assertIsNone(data["board"][2][2])
        self.assertIn("吃掉狼", turn.facts)
        self.assertEqual(data["next"], AI)

    def test_advance_invalid_payloads_do_not_mutate_state(self):
        payloads = [
            "garbage", "", "[]", "null", "123", '"A7"', "{}",
            '{"from":"A7","to":"A6"}',
            '{"from":[6,0]}',
            '{"from":[6,0],"to":[5,0],"extra":1}',
            '{"action":"hint","from":[6,0],"to":[5,0]}',
            '{"from":[true,0],"to":[5,0]}',
            '{"from":[6,0],"to":[-1,0]}',
            '{"from":[9,0],"to":[5,0]}',
            {"from": [6, 0]},
            {"from": [6, 0], "to": [5, 0], "extra": True},
            {"from": "A7", "to": "A6"},
            None, 42,
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                self.assert_rejected(self.data, payload, "没看懂")

    def test_advance_invalid_payloads_do_not_consume_rng(self):
        rng = random.Random(99)
        for payload in ("garbage", '{"from":[6,0]}', '{"action":"hint","from":[6,0],"to":[5,0]}'):
            with self.subTest(payload=payload):
                state = rng.getstate()
                self.game.advance(self.data, payload, rng)
                self.assertEqual(rng.getstate(), state)

    def test_advance_does_not_touch_rng_even_for_a_legal_move(self):
        turn = self.game.advance(self.data, '{"from":[6,0],"to":[5,0]}', NoRandom())
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["next"], AI)

    def test_advance_wrong_turn_does_not_mutate_state(self):
        self.game.advance(self.data, '{"from":[6,0],"to":[5,0]}', self.rng)
        before = copy.deepcopy(self.data)
        rng_state = self.rng.getstate()
        turn = self.game.advance(self.data, '{"from":[8,0],"to":[8,1]}', self.rng)
        self.assertFalse(turn.finished)
        self.assertIn("等", turn.facts)
        self.assertEqual(self.data, before)
        self.assertEqual(self.rng.getstate(), rng_state)

    def test_advance_after_game_over_does_not_mutate_state(self):
        finished = self.state_of((HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6))
        self.game.advance(finished, self.payload((1, 3), (0, 3)), self.rng)
        stopped = self.state_of((HUMAN, "cat", 8, 6), (AI, "cat", 0, 6))
        self.game.concede(stopped)
        for data in (finished, stopped):
            with self.subTest(status=data["status"]):
                before = copy.deepcopy(data)
                rng_state = self.rng.getstate()
                turn = self.game.advance(data, self.payload((8, 6), (8, 5)), self.rng)
                self.assertFalse(turn.finished)
                self.assertTrue(turn.facts)
                self.assertEqual(data, before)
                self.assertEqual(self.rng.getstate(), rng_state)
                self.assertIsNone(self.game.ai_delay(data))

    def test_advance_rejects_own_piece_and_own_den(self):
        for payload, keyword in [
            (self.payload((6, 0), (6, 2)), "自己的棋子"),
            (self.payload((8, 0), (7, 1)), "自己的棋子"),
            (self.payload((8, 6), (7, 5)), "自己的棋子"),
        ]:
            with self.subTest(payload=payload):
                self.assert_rejected(self.data, payload, keyword)
        data = self.state_of((HUMAN, "lion", 7, 3), (HUMAN, "cat", 8, 6), (AI, "elephant", 2, 6), (AI, "cat", 0, 6))
        self.assert_rejected(data, self.payload((7, 3), (8, 3)), "自己的兽穴")

    def test_advance_rejects_bad_geometry_with_messages(self):
        self.assert_rejected(self.data, self.payload((6, 6), (5, 5)), "斜走")
        self.assert_rejected(self.data, self.payload((6, 2), (4, 2)), "走一格")
        data = self.state_of((HUMAN, "tiger", 2, 0), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6))
        self.assert_rejected(data, self.payload((2, 0), (6, 0)), "隔空")
        data = self.state_of((HUMAN, "lion", 4, 0), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6))
        self.assert_rejected(data, self.payload((4, 0), (4, 4)), "对岸第一格")
        self.assert_rejected(data, self.payload((4, 0), (4, 2)), "对岸第一格")

    def test_advance_rejects_water_moves_with_messages(self):
        self.assert_rejected(self.data, self.payload((6, 2), (5, 2)), "只有鼠能进入河流")
        self.assert_rejected(self.data, self.payload((6, 4), (5, 4)), "只有鼠能进入河流")
        data = self.state_of((HUMAN, "rat", 3, 1), (AI, "cat", 3, 0), (HUMAN, "cat", 8, 6), (AI, "elephant", 2, 6))
        self.assert_rejected(data, self.payload((3, 1), (3, 0)), "水中的鼠不能捕食岸上的棋子")
        data = self.state_of((HUMAN, "cat", 3, 0), (AI, "rat", 3, 1), (HUMAN, "cat", 8, 6), (AI, "elephant", 2, 6))
        self.assert_rejected(data, self.payload((3, 0), (3, 1)), "岸上的棋子不能捕食水中的鼠")
        data = self.state_of((HUMAN, "rat", 3, 0), (AI, "rat", 3, 1), (HUMAN, "cat", 8, 6), (AI, "elephant", 2, 6))
        self.assert_rejected(data, self.payload((3, 0), (3, 1)), "岸上的棋子不能捕食水中的鼠")

    def test_advance_rejects_rank_and_rat_elephant_with_messages(self):
        def board_with(human_kind, ai_kind):
            return ((HUMAN, human_kind, 2, 2), (AI, ai_kind, 2, 3),
                    (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6))

        data = self.state_of(*board_with("dog", "dog"))
        self.assert_rejected(data, self.payload((2, 2), (2, 3)), "同等级")
        data = self.state_of(*board_with("elephant", "rat"))
        self.assert_rejected(data, self.payload((2, 2), (2, 3)), "象不能吃鼠")
        data = self.state_of(*board_with("cat", "wolf"))
        self.assert_rejected(data, self.payload((2, 2), (2, 3)), "等级比对方低")
        data = self.state_of(*board_with("rat", "wolf"))
        self.assert_rejected(data, self.payload((2, 2), (2, 3)), "等级比对方低")

    def test_advance_rejects_blocked_jump_with_message(self):
        data = self.state_of((HUMAN, "tiger", 2, 1), (AI, "rat", 4, 1), (HUMAN, "cat", 8, 6), (AI, "elephant", 2, 6))
        self.assert_rejected(data, self.payload((2, 1), (6, 1)), "河中有鼠挡路")
        data = self.state_of((HUMAN, "lion", 4, 0), (AI, "rat", 4, 2), (HUMAN, "cat", 8, 6), (AI, "elephant", 2, 6))
        self.assert_rejected(data, self.payload((4, 0), (4, 3)), "河中有鼠挡路")
        data = self.state_of((HUMAN, "lion", 4, 0), (AI, "elephant", 4, 3), (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6))
        self.assert_rejected(data, self.payload((4, 0), (4, 3)), "等级比对方低")

    def test_advance_rejects_two_step_piece_moves_and_same_square(self):
        self.assert_rejected(self.data, self.payload((6, 0), (4, 0)), "走一格")
        self.assert_rejected(self.data, self.payload((6, 0), (6, 0)), "相同")
        self.assert_rejected(self.data, self.payload((4, 4), (4, 5)), "没有棋子")

    def test_advance_without_any_legal_human_move_adjudicates(self):
        data = self.state_of((HUMAN, "elephant", 6, 1), (AI, "rat", 6, 0), (AI, "rat", 6, 2), (AI, "rat", 7, 1))
        before_board = copy.deepcopy(data["board"])
        rng_state = self.rng.getstate()
        turn = self.game.advance(data, "not even json", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["winning_reason"], "no_moves")
        self.assertEqual(data["board"], before_board)
        self.assertEqual(data["moves"], [])
        self.assertEqual(self.rng.getstate(), rng_state)
        self.assertIn("走法", turn.facts)


# ===========================================================================
# 公开视图（显式白名单与深拷贝）
# ===========================================================================
class JunglePublicViewTests(JungleBase):
    def test_public_keys_match_explicit_allowlist(self):
        view = self.game.public(self.data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertEqual(view["rules_version"], RULES_VERSION)
        self.assertEqual(RULES_VERSION, "jc-1.0")

    def test_public_board_shape_cells_and_counts(self):
        view = self.game.public(self.data)
        board = view["board"]
        self.assertIsInstance(board, list)
        self.assertEqual(len(board), ROWS)
        for r, row in enumerate(board):
            self.assertIsInstance(row, list)
            self.assertEqual(len(row), COLS)
            for c, cell in enumerate(row):
                if cell is not None:
                    self.assertEqual(set(cell), {"side", "kind"}, (r, c))
                    self.assertIn(cell["side"], SIDES)
                    self.assertIn(cell["kind"], RANK)
                    self.assertIsNot(cell, self.data["board"][r][c])
        self.assertEqual(view["piece_counts"], {"human": 8, "ai": 8})
        self.assertEqual(view["next"], HUMAN)
        self.assertEqual(view["move_count"], 0)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["winning_reason"], "")
        self.assertEqual(set(view["legal_moves"][0]), {"from", "to", "jump", "capture"})

    def test_public_board_is_deep_copied(self):
        view = self.game.public(self.data)
        snapshot_view = copy.deepcopy(view)
        private_snapshot = copy.deepcopy(self.data)
        # Mutating the view must never touch the private state.
        view["board"][0][0]["kind"] = "rat"
        view["board"][0][1] = {"side": HUMAN, "kind": "cat"}
        view["board"][3][1] = {"side": AI, "kind": "rat"}
        view["legal_moves"][0]["from"][0] = 99
        view["legal_moves"].append({"from": [0, 0], "to": [0, 1], "jump": False, "capture": False})
        view["piece_counts"]["human"] = 0
        view["next"] = "ai"
        view["status"] = "user_won"
        self.assertEqual(self.data, private_snapshot)
        # And mutating the private state must not change an older projection.
        fresh = self.game.public(self.data)
        self.data["board"][2][0]["kind"] = "elephant"
        self.data["moves"].append({"from": [0, 0], "to": [0, 1], "side": AI, "kind": "lion",
                                   "captured": None, "jump": False})
        self.data["next"] = "ai"
        self.assertEqual(fresh, snapshot_view)

    def test_public_legal_moves_only_on_human_turn(self):
        view = self.game.public(self.data)
        expected = self.game.generate_moves(self.data["board"], HUMAN)
        self.assertEqual(len(view["legal_moves"]), len(expected))
        self.assertEqual(len(expected), 24)
        # After the human moves it is the AI's turn: no legal moves are advertised.
        self.game.advance(self.data, self.payload((6, 0), (5, 0)), self.rng)
        view = self.game.public(self.data)
        self.assertEqual(view["next"], AI)
        self.assertEqual(view["legal_moves"], [])
        # After the AI replies, the human receives a fresh, non-empty set.
        asyncio.run(self.game.ai_turn(self.data, random.Random(2), no_model))
        view = self.game.public(self.data)
        self.assertEqual(view["next"], HUMAN)
        expected = self.game.generate_moves(self.data["board"], HUMAN)
        self.assertGreater(len(expected), 0)
        self.assertEqual(len(view["legal_moves"]), len(expected))
        # Once finished, nothing is advertised as playable.
        data = self.state_of((HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6))
        self.game.advance(data, self.payload((1, 3), (0, 3)), self.rng)
        view = self.game.public(data)
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["legal_moves"], [])

    def test_public_legal_moves_match_generation_and_flags(self):
        board = self.board_of((HUMAN, "lion", 4, 0), (AI, "wolf", 4, 3),
                              (HUMAN, "tiger", 2, 1), (AI, "dog", 6, 1),
                              (HUMAN, "cat", 8, 6), (AI, "elephant", 0, 0))
        data = self.state_of((HUMAN, "lion", 4, 0), (AI, "wolf", 4, 3),
                             (HUMAN, "tiger", 2, 1), (AI, "dog", 6, 1),
                             (HUMAN, "cat", 8, 6), (AI, "elephant", 0, 0))
        view = self.game.public(data)
        expected = self.game.generate_moves(board, HUMAN)
        actual = [(tuple(item["from"]), tuple(item["to"])) for item in view["legal_moves"]]
        self.assertEqual(actual, [((fr, fc), (tr, tc)) for fr, fc, tr, tc in expected])
        by_pair = {pair: item for pair, item in zip(actual, view["legal_moves"])}
        jump_capture = by_pair[((4, 0), (4, 3))]
        self.assertTrue(jump_capture["jump"])
        self.assertTrue(jump_capture["capture"])
        tiger_capture = by_pair[((2, 1), (6, 1))]
        self.assertTrue(tiger_capture["jump"])
        self.assertTrue(tiger_capture["capture"])
        quiet = by_pair[((4, 0), (3, 0))]
        self.assertFalse(quiet["jump"])
        self.assertFalse(quiet["capture"])
        for item in view["legal_moves"]:
            if (tuple(item["from"]), tuple(item["to"])) not in {((4, 0), (4, 3)), ((2, 1), (6, 1))}:
                self.assertFalse(item["jump"])
            self.assertNotIn("captured", item)

    def test_public_last_move_and_history_shape(self):
        view = self.game.public(self.data)
        self.assertIsNone(view["last_move"])
        self.assertEqual(view["history"], [])
        self.game.advance(self.data, self.payload((6, 0), (5, 0)), self.rng)
        view = self.game.public(self.data)
        self.assertEqual(view["move_count"], 1)
        self.assertEqual(view["last_move"], {"from": [6, 0], "to": [5, 0], "side": HUMAN,
                                             "kind": "elephant", "captured": None, "jump": False})
        self.assertEqual(len(view["history"]), 1)
        history = view["history"][0]
        self.assertEqual(history["from"], [6, 0])
        self.assertEqual(history["to"], [5, 0])
        self.assertEqual(history["side"], HUMAN)
        self.assertEqual(history["kind"], "elephant")
        self.assertIsNone(history["captured"])
        self.assertFalse(history["jump"])
        self.assertIn("象从 A7 到 A6", history["text"])
        self.assertIsNot(history["from"], self.data["moves"][0]["from"])

    def test_public_history_text_mentions_capture_and_jump(self):
        data = self.state_of((HUMAN, "lion", 4, 0), (AI, "wolf", 4, 3),
                             (HUMAN, "cat", 8, 6), (AI, "elephant", 2, 6))
        turn = self.game.advance(data, self.payload((4, 0), (4, 3)), self.rng)
        self.assertFalse(turn.finished)
        view = self.game.public(data)
        last = view["last_move"]
        self.assertEqual(last["from"], [4, 0])
        self.assertEqual(last["to"], [4, 3])
        self.assertEqual(last["captured"], "wolf")
        self.assertTrue(last["jump"])
        text = view["history"][-1]["text"]
        self.assertIn("狮从 A5 到 D5", text)
        self.assertIn("吃掉狼", text)
        self.assertIn("跳过河流", text)
        self.assertIn("吃掉狼", turn.facts)

    def test_public_history_is_limited_to_the_last_six_moves(self):
        data = self.game.start({}, random.Random(1))
        rng = random.Random(2024)
        for _ in range(16):
            if data["status"] != "playing":
                break
            if data["next"] == HUMAN:
                legal = self.game.legal(data["board"], HUMAN)
                if not legal:
                    break
                choice = legal[len(legal) // 2]
                self.game.advance(data, self.payload(choice[:2], choice[2:]), rng)
            else:
                asyncio.run(self.game.ai_turn(data, rng, no_model))
        self.assertEqual(len(data["moves"]), 16)
        view = self.game.public(data)
        self.assertEqual(view["move_count"], 16)
        self.assertEqual(len(view["history"]), 6)
        self.assertEqual([item["text"] for item in view["history"]],
                         [self.game.record_text(record) for record in data["moves"][-6:]])
        self.assertEqual(view["history"][-1]["from"], data["moves"][-1]["from"])
        self.assertEqual(view["last_move"]["from"], data["moves"][-1]["from"])
        self.assertEqual(view["last_move"]["to"], data["moves"][-1]["to"])
        self.assertEqual(view["last_move"]["side"], data["moves"][-1]["side"])

    def test_public_in_trap_lists_only_debuffed_pieces(self):
        data = self.state_of((HUMAN, "wolf", 0, 2), (AI, "wolf", 8, 2),
                             (HUMAN, "cat", 8, 6), (AI, "cat", 0, 5))
        view = self.game.public(data)
        self.assertEqual(view["in_trap"], [
            {"at": [0, 2], "side": HUMAN, "kind": "wolf"},
            {"at": [8, 2], "side": AI, "kind": "wolf"},
        ])
        turn = self.game.advance(data, self.payload((0, 2), (0, 1)), self.rng)
        self.assertFalse(turn.finished)
        view = self.game.public(data)
        self.assertEqual(view["next"], AI)
        self.assertEqual(view["in_trap"], [{"at": [8, 2], "side": AI, "kind": "wolf"}])
        # A piece on its own trap is not "in_trap" (it keeps its normal rank).
        data = self.state_of((HUMAN, "wolf", 8, 2), (AI, "cat", 0, 5), (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6))
        self.assertEqual(self.game.public(data)["in_trap"], [])

    def test_public_piece_counts_after_capture(self):
        data = self.state_of((HUMAN, "lion", 2, 2), (AI, "wolf", 2, 3), (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6))
        data["board"][2][3] = {"side": AI, "kind": "wolf"}
        data["board"][1][1] = {"side": AI, "kind": "dog"}
        data["piece_counts"] = {"human": 99, "ai": -3}  # public must compute from the board, not trust junk
        view = self.game.public(data)
        self.assertEqual(view["piece_counts"], {"human": 2, "ai": 3})
        self.game.advance(data, self.payload((2, 2), (2, 3)), self.rng)
        view = self.game.public(data)
        self.assertEqual(view["piece_counts"], {"human": 2, "ai": 2})
        self.assertEqual(sum(1 for row in view["board"] for cell in row if cell and cell["side"] == AI), 2)

    def test_public_finished_view_has_status_reason_and_no_legal_moves(self):
        data = self.state_of((HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6))
        self.game.advance(data, self.payload((1, 3), (0, 3)), self.rng)
        view = self.game.public(data)
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["winning_reason"], "den")
        self.assertEqual(view["next"], AI)
        self.assertEqual(view["legal_moves"], [])
        self.assertEqual(view["piece_counts"], {"human": 2, "ai": 1})
        self.assertEqual(view["move_count"], 1)
        self.assertEqual(view["last_move"]["from"], [1, 3])
        self.assertEqual(view["last_move"]["to"], [0, 3])
        self.assertEqual(view["board"][0][3], {"side": HUMAN, "kind": "lion"})
        self.assertIsNone(view["board"][1][3])

    def test_public_coordinates_rules_and_instructions(self):
        view = self.game.public(self.data)
        self.assertEqual(view["rules"], self.game.instructions(self.data))
        self.assertEqual(view["coordinates"], self.game.opening_coordinates())
        for token in ("A–G", "1–9", "红方", "蓝方"):
            self.assertIn(token, view["coordinates"])
        for token in ("jc-1.0", "鼠", "兽穴", "陷阱"):
            self.assertIn(token, view["rules"])

    def test_public_is_json_serializable_and_roundtrips(self):
        self.game.advance(self.data, self.payload((6, 0), (5, 0)), self.rng)
        asyncio.run(self.game.ai_turn(self.data, random.Random(2), no_model))
        view = self.game.public(self.data)
        text = json.dumps(view, ensure_ascii=False, sort_keys=True)
        loaded = json.loads(text)
        self.assertEqual(loaded, view)
        self.assertEqual(loaded["move_count"], 2)
        self.assertEqual(loaded["next"], HUMAN)
        self.assertEqual(len(loaded["history"]), 2)
        self.assertEqual(self.game.public(self.data), view)

    def test_public_never_contains_search_internals(self):
        self.game.advance(self.data, self.payload((6, 0), (5, 0)), self.rng)
        asyncio.run(self.game.ai_turn(self.data, random.Random(2), no_model))
        view = self.game.public(self.data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        for forbidden in ("score", "nodes", "depth", "search", "best_move", "candidates",
                          "evaluations", "deadline", "tt", "moves", "winning_cells", "value"):
            self.assertNotIn(forbidden, view)
        # No internal list/dict references survive in the projection.
        for key in ("legal_moves", "history", "in_trap", "piece_counts"):
            self.assertIsNot(view[key], self.data.get(key))
        json.dumps(view, ensure_ascii=False, allow_nan=False)

    def test_public_last_move_and_history_are_detached_copies(self):
        self.game.advance(self.data, self.payload((6, 0), (5, 0)), self.rng)
        view = self.game.public(self.data)
        before = copy.deepcopy(self.data)
        view["last_move"]["from"][0] = 42
        view["last_move"]["to"][1] = 42
        view["history"][-1]["to"][0] = 42
        view["history"][-1]["text"] = "forged"
        view["history"].append({"from": [0, 0], "to": [0, 1]})
        self.assertEqual(self.data, before)
        fresh = self.game.public(self.data)
        self.data["moves"][-1]["from"][0] = 9
        self.data["moves"][-1]["to"][1] = 9
        self.assertEqual(fresh["last_move"]["from"], [6, 0])
        self.assertEqual(fresh["last_move"]["to"], [5, 0])
        self.assertEqual(fresh["history"][-1]["to"], [5, 0])
        self.assertNotEqual(fresh["last_move"], self.data["moves"][-1])

    def test_public_trap_view_and_json_after_trap_move(self):
        data = self.state_of((HUMAN, "wolf", 0, 2), (AI, "wolf", 8, 2), (HUMAN, "cat", 8, 6), (AI, "cat", 0, 5))
        view = self.game.public(data)
        json.loads(json.dumps(view, ensure_ascii=False))
        self.assertEqual(view["in_trap"][0]["at"], [0, 2])
        self.assertEqual(view["in_trap"][1]["at"], [8, 2])


# ===========================================================================
# 本地 AI
# ===========================================================================
class JungleAITests(JungleBase):
    def opening_reply_board(self):
        data = self.game.start({}, random.Random(1))
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        return data

    async def play(self, plies=16, node_limit=None, rng_seed=2024):
        if node_limit is not None:
            self.game.NODE_LIMIT = node_limit
            self.game.SEARCH_DEPTH = 2
        data = self.game.start({}, random.Random(1))
        rng = random.Random(rng_seed)
        for _ in range(plies):
            if data["status"] != "playing":
                break
            if data["next"] == HUMAN:
                legal = self.game.legal(data["board"], HUMAN)
                if not legal:
                    break
                choice = legal[len(legal) // 2]
                self.game.advance(data, self.payload(choice[:2], choice[2:]), rng)
            else:
                await self.game.ai_turn(data, rng, no_model)
        return data

    # -------------------------------------------------------------- search API
    def test_best_move_returns_legal_opening_reply(self):
        data = self.opening_reply_board()
        legal = set(self.game.legal(data["board"], AI))
        move, score, nodes = self.game.best_move(data["board"], AI)
        self.assertIn(move, legal)
        self.assertIsInstance(score, int)
        self.assertIsInstance(nodes, int)
        self.assertGreater(nodes, 0)
        self.assertLessEqual(nodes, self.game.NODE_LIMIT)
        self.assertEqual(self.game.NODE_LIMIT, 8000)
        self.assertGreaterEqual(self.game.SEARCH_DEPTH, 3)

    def test_best_move_works_for_human_side_too(self):
        legal = set(self.game.legal(self.data["board"], HUMAN))
        move, _score, nodes = self.game.best_move(self.data["board"], HUMAN)
        self.assertIn(move, legal)
        self.assertLessEqual(nodes, self.game.NODE_LIMIT)

    def test_best_move_returns_none_when_no_moves(self):
        board = self.board_of((HUMAN, "cat", 8, 6))
        self.assertEqual(self.game.best_move(board, AI), (None, 0, 0))
        board = self.board_of((AI, "cat", 0, 6))
        self.assertEqual(self.game.best_move(board, HUMAN), (None, 0, 0))

    def test_best_move_rejects_unknown_side(self):
        with self.assertRaises(ValueError):
            self.game.best_move(self.data["board"], "blue")
        with self.assertRaises(ValueError):
            self.game.best_move(self.data["board"], None)

    def test_best_move_is_deterministic(self):
        data = self.opening_reply_board()
        board = data["board"]
        first = self.game.best_move(board, AI, max_depth=3, node_limit=1500)
        second = self.game.best_move(board, AI, max_depth=3, node_limit=1500)
        self.assertEqual(first, second)
        other_game = JungleChessGame()
        third = other_game.best_move(copy.deepcopy(board), AI, max_depth=3, node_limit=1500)
        self.assertEqual(first, third)
        self.assertIsInstance(first[0], tuple)
        self.assertEqual(len(first[0]), 4)
        self.assertLessEqual(first[2], 1500)

    def test_best_move_respects_node_budget(self):
        data = self.opening_reply_board()
        legal = set(self.game.legal(data["board"], AI))
        for limit in (1, 3, 7, 50, 333, 1000, 4321):
            with self.subTest(limit=limit):
                move, score, nodes = self.game.best_move(data["board"], AI, max_depth=4, node_limit=limit)
                self.assertIn(move, legal)
                self.assertIsInstance(score, int)
                self.assertGreaterEqual(nodes, 0)
                self.assertLessEqual(nodes, limit)

    def test_best_move_default_budget_is_bounded_and_fast(self):
        data = self.opening_reply_board()
        start = time.perf_counter()
        move, score, nodes = self.game.best_move(data["board"], AI)
        elapsed = time.perf_counter() - start
        self.assertIn(move, set(self.game.legal(data["board"], AI)))
        self.assertLessEqual(nodes, self.game.NODE_LIMIT)
        self.assertLess(elapsed, 5.0)  # generous upper bound for slow CI machines

    def test_best_move_zero_depth_still_returns_legal_move(self):
        data = self.opening_reply_board()
        move, score, nodes = self.game.best_move(data["board"], AI, max_depth=0)
        self.assertIn(move, set(self.game.legal(data["board"], AI)))
        self.assertEqual(nodes, 0)
        self.assertIsInstance(score, int)

    def test_best_move_respects_time_limit(self):
        data = self.opening_reply_board()
        start = time.perf_counter()
        move, score, nodes = self.game.best_move(
            data["board"], AI, max_depth=4, node_limit=1_000_000, time_limit=0.0)
        elapsed = time.perf_counter() - start
        self.assertIn(move, set(self.game.legal(data["board"], AI)))
        self.assertGreater(nodes, 0)
        # The node budget is huge, so stopping far below it shows the wall-clock guard fired.
        self.assertLess(nodes, 100_000)
        self.assertLess(elapsed, 2.0)
        self.assertIsInstance(score, int)

    def test_best_move_does_not_mutate_board(self):
        data = self.opening_reply_board()
        board = data["board"]
        snapshot = copy.deepcopy(board)
        self.game.best_move(board, AI, max_depth=3, node_limit=1500)
        self.assertEqual(board, snapshot)

    # ------------------------------------------------------------ tactics/quality
    def test_best_move_takes_immediate_den_win(self):
        board = self.board_of((AI, "lion", 7, 3), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6), (HUMAN, "rat", 6, 6))
        move, score, nodes = self.game.best_move(board, AI)
        self.assertEqual(move, (7, 3, 8, 3))
        self.assertEqual(score, WIN_SCORE)
        self.assertEqual(nodes, 0)

    def test_best_move_prefers_den_win_over_material_capture(self):
        board = self.board_of((AI, "lion", 7, 3), (AI, "tiger", 2, 2), (HUMAN, "leopard", 2, 3),
                              (HUMAN, "cat", 8, 6), (HUMAN, "rat", 6, 6))
        legal = self.game.generate_moves(board, AI)
        self.assertIn((2, 2, 2, 3), legal)  # a free tiger-takes-leopard capture exists
        move, score, nodes = self.game.best_move(board, AI)
        self.assertEqual(move, (7, 3, 8, 3))
        self.assertEqual(score, WIN_SCORE)
        self.assertEqual(nodes, 0)

    def test_best_move_takes_free_leopard_with_lion(self):
        board = self.board_of((AI, "lion", 2, 2), (HUMAN, "leopard", 2, 3), (AI, "elephant", 2, 6),
                              (HUMAN, "cat", 8, 6), (HUMAN, "rat", 6, 6))
        move, _score, _nodes = self.game.best_move(board, AI)
        self.assertEqual(move, (2, 2, 2, 3))
        self.assertEqual(board[2][3], {"side": HUMAN, "kind": "leopard"})

    def test_best_move_rat_takes_elephant(self):
        board = self.board_of((AI, "rat", 2, 2), (HUMAN, "elephant", 2, 3), (AI, "elephant", 6, 0),
                              (HUMAN, "cat", 8, 6))
        move, _score, _nodes = self.game.best_move(board, AI)
        self.assertEqual(move, (2, 2, 2, 3))

    def test_best_move_never_offers_elephant_to_rat(self):
        board = self.board_of((AI, "elephant", 2, 2), (HUMAN, "rat", 2, 3), (HUMAN, "cat", 8, 6))
        legal = self.game.generate_moves(board, AI)
        self.assertNotIn((2, 2, 2, 3), legal)
        self.assertFalse(self.game.can_capture(board, 2, 2, 2, 3))
        move, _score, _nodes = self.game.best_move(board, AI)
        self.assertIn(move, legal)
        self.assertNotEqual(move[2:], (2, 3))

    def test_best_move_defends_den_threat_by_capturing_trapper(self):
        # Human lion sits on the AI trap at (1,3), threatening the AI den at (0,3).
        # The AI dog at (1,2) can take it because the trapper has rank 0.
        board = self.board_of((HUMAN, "lion", 1, 3), (AI, "dog", 1, 2), (AI, "elephant", 2, 6),
                              (HUMAN, "cat", 8, 6), (HUMAN, "rat", 6, 6))
        self.assertIn((1, 3), self.targets(board, AI, 1, 2))
        move, _score, _nodes = self.game.best_move(board, AI)
        self.assertEqual(move, (1, 2, 1, 3))

    def test_best_move_avoids_hanging_elephant_to_rat(self):
        # Moving the elephant to (3,0) lets the human rat at (4,0) eat it next move.
        board = self.board_of((AI, "elephant", 2, 0), (HUMAN, "rat", 4, 0), (HUMAN, "cat", 8, 6))
        legal = self.game.generate_moves(board, AI)
        self.assertIn((2, 0, 3, 0), legal)
        self.assertIn((4, 0, 3, 0), self.game.generate_moves(self.game.moved(board, (2, 0, 3, 0)), HUMAN))
        move, _score, _nodes = self.game.best_move(board, AI)
        self.assertIn(move, legal)
        self.assertNotEqual(move, (2, 0, 3, 0))
        self.assertIn(move, {(2, 0, 1, 0), (2, 0, 2, 1)})

    def test_best_move_avoids_second_hanging_elephant(self):
        # Elephant at (5,0) can retreat to (6,0); stepping to (4,0) hangs it to the rat at (3,0).
        board = self.board_of((AI, "elephant", 5, 0), (HUMAN, "rat", 3, 0), (HUMAN, "cat", 8, 6))
        legal = self.game.generate_moves(board, AI)
        self.assertIn((5, 0, 4, 0), legal)
        move, _score, _nodes = self.game.best_move(board, AI)
        self.assertEqual(move, (5, 0, 6, 0))
        self.assertIn((3, 0, 4, 0), self.game.generate_moves(self.game.moved(board, (5, 0, 4, 0)), HUMAN))

    # ------------------------------------------------------------------ ai_turn
    async def test_ai_turn_applies_a_legal_reply(self):
        data = self.game.start({}, random.Random(1))
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        legal = set(self.game.legal(data["board"], AI))
        before = copy.deepcopy(data["board"])
        turn = await self.game.ai_turn(data, random.Random(42), no_model)
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(len(data["moves"]), 2)
        last = data["moves"][-1]
        self.assertEqual(last["side"], AI)
        self.assertIn(tuple(last["from"] + last["to"]), legal)
        fr, fc, tr, tc = last["from"] + last["to"]
        self.assertIsNone(data["board"][fr][fc])
        self.assertEqual(data["board"][tr][tc]["side"], AI)
        self.assertEqual(sum(1 for row in data["board"] for cell in row if cell and cell["side"] == AI), 8)
        self.assertEqual(sum(1 for row in data["board"] for cell in row if cell and cell["side"] == HUMAN), 8)
        self.assertNotEqual(data["board"], before)
        self.assertTrue(turn.generated)
        self.assertIn("我走", turn.facts)
        self.assertIn("轮到你了", turn.facts)
        self.assertTrue(any(turn.facts.count(token) for token in ("鼠", "猫", "狗", "狼", "豹", "虎", "狮", "象")))

    async def test_ai_turn_runs_search_in_worker_thread(self):
        data = self.game.start({}, random.Random(1))
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        # The thread hand-off is what matters here; a tiny budget keeps this test quick.
        self.game.NODE_LIMIT = 600
        self.game.SEARCH_DEPTH = 2
        calls = []
        original = asyncio.to_thread

        async def fake(fn, *args, **kwargs):
            calls.append(getattr(fn, "__name__", ""))
            return await original(fn, *args, **kwargs)

        with mock.patch.object(jc.asyncio, "to_thread", new=fake):
            turn = await self.game.ai_turn(data, random.Random(3), no_model)
        self.assertEqual(calls, ["best_move"])
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], HUMAN)

    async def test_ai_turn_does_not_call_model_or_rng(self):
        data = self.game.start({}, random.Random(1))
        self.game.advance(data, self.payload((6, 0), (5, 0)), NoRandom())
        turn = await self.game.ai_turn(data, NoRandom(), no_model)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.companion_line, "")

    async def test_ai_turn_ends_game_when_ai_has_no_moves(self):
        data = self.state_of((AI, "elephant", 2, 1), (HUMAN, "rat", 1, 1), (HUMAN, "rat", 2, 0),
                             (HUMAN, "rat", 2, 2), next_turn=AI)
        before = copy.deepcopy(data)
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["winning_reason"], "no_moves")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["moves"], [])
        self.assertEqual(data["board"], before["board"])
        self.assertEqual(data["next"], AI)

    async def test_ai_turn_ignores_wrong_turn(self):
        before = copy.deepcopy(self.data)
        turn = await self.game.ai_turn(self.data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.facts)
        self.assertEqual(self.data, before)

    async def test_ai_turn_after_finish_is_a_readonly_reminder(self):
        data = self.state_of((HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6))
        self.game.advance(data, self.payload((1, 3), (0, 3)), self.rng)
        before = copy.deepcopy(data)
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.facts)
        self.assertEqual(data, before)

    async def test_ai_turn_wins_by_immediate_den_entry(self):
        data = self.state_of((AI, "lion", 7, 3), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6),
                             (HUMAN, "rat", 6, 6), next_turn=AI)
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["winning_reason"], "den")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["moves"][-1]["from"] + data["moves"][-1]["to"], [7, 3, 8, 3])
        self.assertEqual(data["moves"][-1]["side"], AI)

    async def test_ai_turn_wins_by_capturing_last_piece(self):
        data = self.state_of((AI, "lion", 2, 2), (HUMAN, "cat", 2, 3), next_turn=AI)
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["winning_reason"], "capture_all")
        self.assertEqual(data["moves"][-1]["from"] + data["moves"][-1]["to"], [2, 2, 2, 3])

    async def test_ai_turn_wins_by_leaving_human_without_moves(self):
        data = self.state_of((HUMAN, "elephant", 6, 1), (AI, "elephant", 6, 0), (AI, "elephant", 6, 2),
                             (AI, "elephant", 7, 1), (AI, "cat", 2, 5), next_turn=AI)
        turn = await self.game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["winning_reason"], "no_moves")
        self.assertEqual(len(data["moves"]), 1)
        self.assertEqual(data["moves"][0]["kind"], "cat")
        self.assertEqual(self.game.legal(data["board"], HUMAN), [])

    def test_ai_delay_values(self):
        self.assertIsNone(self.game.ai_delay(self.data))
        self.assertIsNone(self.game.ai_delay(self.state_of((HUMAN, "cat", 8, 6), next_turn=AI, status="stopped")))
        data = self.game.start({}, random.Random(1))
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        self.assertAlmostEqual(self.game.ai_delay(data), 0.45, places=6)
        self.assertAlmostEqual(self.game.AI_DELAY, 0.45, places=6)
        finished = self.state_of((AI, "lion", 7, 3), (HUMAN, "cat", 8, 6), (HUMAN, "rat", 6, 6), next_turn=AI)
        asyncio.run(self.game.ai_turn(finished, random.Random(1), no_model))
        self.assertIsNone(self.game.ai_delay(finished))
        stopped = self.game.start({}, random.Random(1))
        self.game.concede(stopped)
        self.assertIsNone(self.game.ai_delay(stopped))

    async def test_ai_moves_remain_legal_across_several_plies(self):
        data = self.game.start({}, random.Random(1))
        rng = random.Random(2024)
        verified = 0
        for _ in range(16):
            if data["status"] != "playing":
                break
            if data["next"] == HUMAN:
                legal = self.game.legal(data["board"], HUMAN)
                self.assertTrue(legal, "human should have a move in this deterministic line")
                choice = legal[len(legal) // 2]
                before_count = len(data["moves"])
                turn = self.game.advance(data, self.payload(choice[:2], choice[2:]), rng)
                self.assertIsNotNone(turn)
                self.assertEqual(len(data["moves"]), before_count + 1)
                continue
            legal_before = set(self.game.legal(data["board"], AI))
            self.assertTrue(legal_before)
            before_count = len(data["moves"])
            before_board = copy.deepcopy(data["board"])
            turn = await self.game.ai_turn(data, rng, no_model)
            if len(data["moves"]) > before_count:
                last = data["moves"][-1]
                self.assertEqual(last["side"], AI)
                self.assertIn(tuple(last["from"] + last["to"]), legal_before)
                fr, fc, tr, tc = last["from"] + last["to"]
                self.assertIsNone(data["board"][fr][fc])
                self.assertEqual(data["board"][tr][tc]["side"], AI)
                piece_count_before = sum(1 for row in before_board for cell in row if cell)
                piece_count_after = sum(1 for row in data["board"] for cell in row if cell)
                self.assertIn(piece_count_before - piece_count_after, (0, 1))
                if data["status"] == "playing":
                    self.assertEqual(data["next"], HUMAN)
                    self.assertTrue(self.game.legal(data["board"], HUMAN))
                verified += 1
            else:
                self.assertTrue(turn.finished)
                self.assertEqual(data["winning_reason"], "no_moves")
        self.assertEqual(len(data["moves"]), 16)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["next"], HUMAN)
        self.assertGreaterEqual(verified, 8)
        # Every move record alternates sides and carries required fields.
        for index, record in enumerate(data["moves"]):
            self.assertEqual(record["side"], HUMAN if index % 2 == 0 else AI)
            self.assertEqual(set(record), {"from", "to", "side", "kind", "captured", "jump"})

    async def test_ai_games_are_reproducible_without_rng(self):
        first = await self.play(plies=10, node_limit=400, rng_seed=1)
        second = await self.play(plies=10, node_limit=400, rng_seed=999)
        self.assertGreaterEqual(len(first["moves"]), 8)
        self.assertEqual(first["moves"], second["moves"])
        self.assertEqual(first["board"], second["board"])
        self.assertEqual(first["status"], second["status"])

    def test_local_self_play_reaches_a_consistent_terminal_state(self):
        """A full local game (both sides searched) ends by a real rule, never by an illegal move."""
        # A small deterministic budget finishes a complete game quickly while
        # still driving the real best_move / place / public / scene_details path.
        self.game.NODE_LIMIT = 1200
        self.game.SEARCH_DEPTH = 2
        data = self.game.start({}, random.Random(1))
        terminal_turn = None
        for _ in range(80):
            if data["status"] != "playing":
                break
            side = data["next"]
            legal = set(self.game.generate_moves(data["board"], side))
            move, _score, nodes = self.game.best_move(data["board"], side)
            self.assertIn(move, legal)
            self.assertLessEqual(nodes, self.game.NODE_LIMIT)
            before = len(data["moves"])
            terminal_turn = self.game.place(data, move, side)
            self.assertEqual(len(data["moves"]), before + 1)
            if data["status"] != "playing":
                break
        self.assertNotEqual(data["status"], "playing", "self-play should finish within 80 plies")
        self.assertIn(data["status"], {"user_won", "bot_won"})
        self.assertIn(data["winning_reason"], {"den", "capture_all", "no_moves"})
        self.assertIsNotNone(terminal_turn)
        self.assertTrue(terminal_turn.finished)
        self.assertEqual(terminal_turn.outcome, data["status"])
        if data["winning_reason"] == "no_moves":
            self.assertEqual(self.game.generate_moves(data["board"], data["next"]), [])
        view = self.game.public(data)
        self.assertEqual(view["status"], data["status"])
        self.assertEqual(view["legal_moves"], [])
        self.assertIsNone(self.game.ai_delay(data))
        details = self.game.scene_details(view)
        self.assertIn("获胜", details["summary"])
        self.assertEqual(details["status"], data["status"])
        self.assertEqual(details["move_count"], len(data["moves"]))
        json.loads(json.dumps(view, ensure_ascii=False))


# ===========================================================================
# 钩子：concede / restart / hint / describe_action / scene_details 等
# ===========================================================================
class JungleHookTests(JungleBase):
    def test_controls_shape_and_labels(self):
        controls = self.game.controls(self.data)
        self.assertEqual(controls, {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"})
        self.assertEqual(controls["again_label"], "再来一局")
        self.assertEqual(controls["concede_label"], "结束本局")

    def test_quick_messages_are_complete(self):
        messages = self.game.quick_messages
        self.assertGreaterEqual(len(messages), 3)
        self.assertEqual(len({item[0] for item in messages}), len(messages))
        for item in messages:
            self.assertEqual(len(item), 2)
            self.assertTrue(all(isinstance(text, str) and text.strip() for text in item))
        flat = " ".join(label + " " + text for label, text in messages)
        self.assertIn("这步怎么样", flat)
        self.assertIn("思路", flat)

    def test_roles_and_speech_flags(self):
        self.assertTrue(self.game.companion_speech)
        roles = self.game.player_roles
        self.assertEqual(set(roles), {"human", "ai"})
        self.assertIn("红方", roles["human"])
        self.assertIn("蓝方", roles["ai"])

    def test_opening_explains_setup_and_goal(self):
        before = copy.deepcopy(self.data)
        turn = self.game.opening(self.data)
        self.assertIn("斗兽棋", turn.facts)
        for token in ("红方", "先走", "蓝方", "鼠", "陷阱", "兽穴", "跳"):
            self.assertIn(token, turn.facts)
        self.assertGreater(len(turn.facts), 80)
        self.assertEqual(self.data, before)

    def test_instructions_cover_rule_version_and_key_clauses(self):
        text = self.game.instructions(self.data)
        required = [
            "jc-1.0", "7 列 × 9 行", "红方先走",
            "象(8) > 狮(7) > 虎(6) > 豹(5) > 狼(4) > 狗(3) > 猫(2) > 鼠(1)",
            "鼠可以吃象", "象不能吃鼠", "同级不能互吃",
            "只有鼠能进入河流", "水中的鼠不能吃岸上的棋子", "岸上的棋子（含岸上的鼠）也不能吃水中的鼠",
            "两只鼠都在水里时可以互吃",
            "跳过整条河", "落到对岸第一格", "河面路径中只要有鼠",
            "陷阱", "等级视为 0", "自己的棋子在己方陷阱不受影响",
            "进入对方兽穴立即获胜", "吃光对方棋子获胜", "没有任何合法走法",
            "不设和棋", "0.45",
        ]
        for token in required:
            with self.subTest(token=token):
                self.assertIn(token, text)
        self.assertEqual(self.game.public(self.data)["rules"], text)

    def test_concede_from_playing_sets_stopped(self):
        data = self.game.start({}, random.Random(1))
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        board_before = copy.deepcopy(data["board"])
        moves_before = copy.deepcopy(data["moves"])
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["winning_reason"], "concede")
        self.assertEqual(data["board"], board_before)
        self.assertEqual(data["moves"], moves_before)
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["winning_reason"], "concede")
        self.assertEqual(view["legal_moves"], [])
        self.assertEqual(view["move_count"], 1)

    def test_concede_is_idempotent_and_blocks_play(self):
        data = self.game.start({}, random.Random(1))
        turn = self.game.concede(data)
        self.assertEqual(turn.outcome, "stopped")
        snapshot = copy.deepcopy(data)
        again = self.game.concede(data)
        self.assertTrue(again.finished)
        self.assertEqual(again.outcome, "stopped")
        self.assertEqual(data, snapshot)
        blocked = self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        self.assertFalse(blocked.finished)
        self.assertEqual(data, snapshot)
        self.assertEqual(self.game.hint(data).facts, self.game.hint(snapshot).facts)
        self.assertEqual(data, snapshot)

    def test_concede_does_not_overwrite_finished_outcomes(self):
        won = self.state_of((HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6))
        self.game.advance(won, self.payload((1, 3), (0, 3)), self.rng)
        before = copy.deepcopy(won)
        turn = self.game.concede(won)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(won, before)
        self.assertEqual(won["status"], "user_won")
        self.assertEqual(won["winning_reason"], "den")

        lost = self.state_of((AI, "lion", 7, 3), (HUMAN, "cat", 8, 6), (HUMAN, "rat", 6, 6), next_turn=AI)
        asyncio.run(self.game.ai_turn(lost, random.Random(1), no_model))
        before = copy.deepcopy(lost)
        turn = self.game.concede(lost)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(lost, before)
        self.assertEqual(lost["status"], "bot_won")
        self.assertEqual(lost["winning_reason"], "den")

        drawn = self.state_of((HUMAN, "cat", 8, 6), (AI, "cat", 0, 6), status="draw")
        before = copy.deepcopy(drawn)
        turn = self.game.concede(drawn)
        self.assertEqual(turn.outcome, "draw")
        self.assertEqual(drawn, before)

    def test_restart_creates_fresh_game_and_ignores_previous_view(self):
        data = self.game.start({}, random.Random(1))
        self.game.advance(data, self.payload((8, 6), (8, 5)), self.rng)
        view = self.game.public(data)
        # Simulate a stale/forged previous view: restart must ignore it completely.
        view["board"][0][0] = {"side": HUMAN, "kind": "rat"}
        view["next"] = "ai"
        view["status"] = "user_won"
        view["last_move"] = {"from": [0, 0], "to": [0, 1]}
        view["move_count"] = 999
        view["winning_reason"] = "den"
        snapshot = copy.deepcopy(view)
        fresh = self.game.restart({}, random.Random(99), view)
        self.assertEqual(fresh, self.game.start({}, random.Random(1)))
        self.assertEqual(view, snapshot)
        self.assertEqual(fresh["next"], HUMAN)
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(fresh["moves"], [])
        self.assertEqual(fresh["winning_reason"], "")
        self.assertIsNot(fresh["board"], data["board"])
        self.assertIsNot(fresh["board"][0], data["board"][0])
        self.assertIsNot(fresh["board"][0][0], data["board"][0][0])
        # JSON round-tripped views and None are also safe to ignore.
        self.assertEqual(self.game.restart({}, random.Random(1), json.loads(json.dumps(view))),
                         self.game.start({}, random.Random(1)))
        self.assertEqual(self.game.restart({}, random.Random(1), None), self.game.start({}, random.Random(1)))
        self.assertEqual(self.game.restart({}, random.Random(1), {"junk": [1, 2, 3]}),
                         self.game.start({}, random.Random(1)))
        self.assertEqual(self.game.public(fresh), self.game.public(self.game.start({}, random.Random(1))))

    def test_restart_after_finish_is_clean(self):
        data = self.state_of((HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6))
        self.game.advance(data, self.payload((1, 3), (0, 3)), self.rng)
        self.assertEqual(data["status"], "user_won")
        fresh = self.game.restart({}, random.Random(1), self.game.public(data))
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(fresh["next"], HUMAN)
        self.assertEqual(fresh["moves"], [])
        self.assertEqual(fresh["winning_reason"], "")
        self.assertEqual(fresh["board"][0][0], {"side": AI, "kind": "lion"})
        self.assertEqual(fresh["board"][8][6], {"side": HUMAN, "kind": "lion"})
        self.assertEqual(fresh["board"][1][3], None)
        view = self.game.public(fresh)
        self.assertEqual(view["legal_moves"] and len(view["legal_moves"]), 24)
        # The old finished state is untouched by restart.
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["winning_reason"], "den")

    def test_hint_is_legal_advice_without_mutating(self):
        before = copy.deepcopy(self.data)
        turn = self.game.hint(self.data)
        self.assertEqual(self.data, before)
        self.assertFalse(turn.finished)
        self.assertIn("建议", turn.facts)
        self.assertIn("不代表必胜", turn.facts)
        found = re.findall(r"[A-G][1-9]", turn.facts)
        self.assertGreaterEqual(len(found), 2, turn.facts)
        source, target = found[0], found[1]
        move = (int(source[1]) - 1, COORDINATES.index(source[0]), int(target[1]) - 1, COORDINATES.index(target[0]))
        legal = self.game.generate_moves(before["board"], HUMAN)
        self.assertIn(move, legal)
        # The suggested move is also accepted by advance.
        data = copy.deepcopy(before)
        replay = self.game.advance(data, self.payload(move[:2], move[2:]), self.rng)
        self.assertFalse(replay.finished)
        self.assertEqual(data["moves"][-1]["from"] + data["moves"][-1]["to"], list(move))

    def test_hint_reports_capture_correctly_when_suggested(self):
        data = self.state_of((HUMAN, "lion", 2, 2), (AI, "wolf", 2, 3), (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6))
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("建议", turn.facts)
        found = re.findall(r"[A-G][1-9]", turn.facts)
        source, target = found[0], found[1]
        move = (int(source[1]) - 1, COORDINATES.index(source[0]), int(target[1]) - 1, COORDINATES.index(target[0]))
        self.assertIn(move, self.game.generate_moves(before["board"], HUMAN))

    def test_hint_waits_for_ai_turn_and_after_finish(self):
        self.game.advance(self.data, self.payload((6, 0), (5, 0)), self.rng)
        before = copy.deepcopy(self.data)
        turn = self.game.hint(self.data)
        self.assertEqual(self.data, before)
        self.assertFalse(turn.finished)
        self.assertIn("等", turn.facts)
        finished = self.state_of((HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6))
        self.game.advance(finished, self.payload((1, 3), (0, 3)), self.rng)
        before = copy.deepcopy(finished)
        turn = self.game.hint(finished)
        self.assertEqual(finished, before)
        self.assertFalse(turn.finished)
        self.assertIn("结束", turn.facts)

    def test_hint_without_human_moves_is_readonly(self):
        data = self.state_of((HUMAN, "elephant", 6, 1), (AI, "rat", 6, 0), (AI, "rat", 6, 2), (AI, "rat", 7, 1))
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("没有合法", turn.facts)

    def test_describe_action_formats_plain_and_wrapped_payloads(self):
        payloads = [
            '{"from":[8,6],"to":[8,5]}',
            '{"from":{"row":8,"col":6},"to":{"row":8,"col":5}}',
            '{"action":"move","from":[8,6],"to":[8,5]}',
            {"from": [8, 6], "to": [8, 5]},
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                self.assertEqual(self.game.describe_action(self.data, payload), "红方狮从 G9 到 F9。")

    def test_describe_action_mentions_capture_and_jump(self):
        data = self.state_of((HUMAN, "lion", 2, 2), (AI, "wolf", 2, 3), (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6))
        self.assertEqual(self.game.describe_action(data, self.payload((2, 2), (2, 3))),
                         "红方狮从 C3 到 D3，打算吃狼。")
        data = self.state_of((HUMAN, "lion", 4, 0), (AI, "wolf", 4, 3), (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6))
        text = self.game.describe_action(data, self.payload((4, 0), (4, 3)))
        self.assertIn("红方狮从 A5 到 D5", text)
        self.assertIn("吃狼", text)
        self.assertIn("跳河", text)
        # An empty landing square has no capture clause.
        data = self.state_of((HUMAN, "lion", 2, 2), (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6))
        self.assertEqual(self.game.describe_action(data, self.payload((2, 2), (2, 3))), "红方狮从 C3 到 D3。")

    def test_describe_action_handles_invalid_payloads(self):
        for payload in (None, "", "garbage", '"A7"', "{}", "[]", '{"from":[9,0],"to":[5,0]}',
                        '{"from":"A7","to":"A6"}', {"from": [6, 0]}, 42, {"from": [6, 0], "to": [5, 0], "x": 1}):
            with self.subTest(payload=payload):
                self.assertEqual(self.game.describe_action(self.data, payload), "我选了一步棋。")
        # Valid coordinates on an empty source are described neutrally without raising.
        text = self.game.describe_action(self.data, self.payload((4, 4), (4, 5)))
        self.assertIn("红方", text)

    def test_describe_action_does_not_mutate_state(self):
        before = copy.deepcopy(self.data)
        self.game.describe_action(self.data, '{"from":[8,6],"to":[8,5]}')
        self.game.describe_action(self.data, '{"from":[8,6],"to":[8,5],"action":"move"}')
        self.game.describe_action(self.data, "garbage")
        self.assertEqual(self.data, before)

    def test_scene_details_from_public_view(self):
        data = self.game.start({}, random.Random(1))
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        asyncio.run(self.game.ai_turn(data, random.Random(2), no_model))
        view = self.game.public(data)
        snapshot = copy.deepcopy(view)
        details = self.game.scene_details(view)
        self.assertEqual(view, snapshot)
        self.assertIsInstance(details, dict)
        self.assertIn("斗兽棋", details["summary"])
        self.assertIn("共 2 手", details["summary"])
        self.assertIn("轮到用户（红方）走棋", details["summary"])
        self.assertIn("红方 8 枚", details["summary"])
        self.assertIn("蓝方 8 枚", details["summary"])
        self.assertEqual(details["move_count"], 2)
        self.assertEqual(details["next"], HUMAN)
        self.assertEqual(details["status"], "playing")
        self.assertEqual(details["winning_reason"], "")
        self.assertEqual(details["piece_counts"], {"human": 8, "ai": 8})
        self.assertEqual(len(details["recent_moves"]), 2)
        self.assertEqual([item["actor"] for item in details["recent_moves"]], [HUMAN, AI])
        self.assertEqual(details["last_move"], details["recent_moves"][-1])
        self.assertIn("象(8)", details["rank_info"])
        self.assertIn("鼠", details["rank_info"])
        self.assertIn("同级不能互吃", details["rank_info"])
        self.assertEqual(details["recent_moves"][0]["from_label"], "A7")
        self.assertEqual(details["recent_moves"][0]["to_label"], "A6")
        self.assertIn("象从 A7 到 A6", details["recent_moves"][0]["text"])

    def test_scene_details_after_finished_games_mentions_reason(self):
        data = self.state_of((HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6), (HUMAN, "cat", 8, 6))
        self.game.advance(data, self.payload((1, 3), (0, 3)), self.rng)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["status"], "user_won")
        self.assertEqual(details["winning_reason"], "den")
        self.assertIn("用户（红方）获胜", details["summary"])
        self.assertIn("踏入对方兽穴", details["summary"])
        self.assertIn("最近一手", details["summary"])
        self.assertEqual(details["piece_counts"], {"human": 2, "ai": 1})
        last = details["last_move"]
        self.assertEqual(last["actor"], HUMAN)
        self.assertEqual(last["from_label"], "D2")
        self.assertEqual(last["to_label"], "D1")
        self.assertIn("狮从 D2 到 D1", last["text"])

        lost = self.state_of((AI, "lion", 7, 3), (HUMAN, "cat", 8, 6), (HUMAN, "rat", 6, 6), next_turn=AI)
        asyncio.run(self.game.ai_turn(lost, random.Random(1), no_model))
        details = self.game.scene_details(self.game.public(lost))
        self.assertEqual(details["status"], "bot_won")
        self.assertEqual(details["winning_reason"], "den")
        self.assertIn("AI伙伴（蓝方）获胜", details["summary"])
        self.assertEqual(details["last_move"]["actor"], AI)

        stopped = self.state_of((HUMAN, "cat", 8, 6), (AI, "cat", 0, 6))
        self.game.concede(stopped)
        details = self.game.scene_details(self.game.public(stopped))
        self.assertEqual(details["status"], "stopped")
        self.assertIn("未分胜负", details["summary"])

        drawn = {"status": "draw", "next": HUMAN, "move_count": 4}
        self.assertIn("双方和棋", self.game.scene_details(drawn)["summary"])

    def test_scene_details_reports_traps_and_rank_info(self):
        data = self.state_of((HUMAN, "wolf", 0, 2), (AI, "wolf", 8, 2), (HUMAN, "cat", 8, 6), (AI, "cat", 0, 5))
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(len(details["in_trap"]), 2)
        self.assertEqual(details["in_trap"][0], {"at": "C1", "side": HUMAN, "kind": "wolf",
                                                 "label": "狼", "effective_rank": 0})
        self.assertEqual(details["in_trap"][1]["at"], "C9")
        self.assertEqual(details["in_trap"][1]["side"], AI)
        self.assertIn("陷阱中", details["summary"])
        self.assertIn("狼（human，C1）", details["summary"])
        self.assertEqual(details["piece_counts"], {"human": 2, "ai": 2})

    def test_scene_details_handles_empty_and_odd_views(self):
        for empty in (None, {}, "x", 5, [], ()):
            with self.subTest(empty=empty):
                self.assertIsNone(self.game.scene_details(empty))
        odd = {
            "status": [],
            "next": {},
            "move_count": True,
            "winning_reason": 3,
            "board": [[{"side": [], "kind": []}], "bad-row", {"x": 1}],
            "piece_counts": {"human": "x", "ai": True},
            "history": [{"from": [], "to": [], "kind": []}, "bad", {"from": [0, 0], "to": [0, 1], "kind": []}],
            "last_move": {"from": [], "to": [], "side": []},
            "in_trap": "nonsense",
        }
        snapshot = copy.deepcopy(odd)
        details = self.game.scene_details(odd)
        self.assertEqual(odd, snapshot)
        self.assertIsInstance(details, dict)
        self.assertEqual(details["status"], "playing")
        self.assertEqual(details["next"], HUMAN)
        self.assertEqual(details["move_count"], 0)
        self.assertEqual(details["piece_counts"], {"human": 0, "ai": 0})
        self.assertIn("走棋", details["summary"])
        # A hand-written valid public view without history still works.
        legacy = {"status": "playing", "next": "ai", "move_count": 3, "board": copy.deepcopy(self.data["board"])}
        details = self.game.scene_details(legacy)
        self.assertEqual(details["move_count"], 3)
        self.assertEqual(details["piece_counts"], {"human": 8, "ai": 8})
        self.assertEqual(details["recent_moves"], [])
        self.assertNotIn("last_move", details)

    def test_scene_details_does_not_mutate_view_and_accepts_json_roundtrip(self):
        data = self.game.start({}, random.Random(1))
        self.game.advance(data, self.payload((8, 6), (8, 5)), self.rng)
        asyncio.run(self.game.ai_turn(data, random.Random(2), no_model))
        view = self.game.public(data)
        snapshot = copy.deepcopy(view)
        first = self.game.scene_details(view)
        self.assertEqual(view, snapshot)
        loaded = json.loads(json.dumps(view, ensure_ascii=False))
        second = self.game.scene_details(loaded)
        self.assertEqual(first, second)
        self.assertEqual(loaded, snapshot)
        self.assertEqual(self.game.scene_details(copy.deepcopy(view)), first)


if __name__ == "__main__":
    unittest.main()
