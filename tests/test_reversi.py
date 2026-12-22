"""Reversi / Othello rules, public projection and local alpha-beta AI."""

import asyncio
import copy
import json
import random
import re
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astrbot_plugin_play_together.game_api import BOARD_GAMES, Game
from astrbot_plugin_play_together.reversi import (
    AI,
    BLACK,
    CORNER_CELLS,
    DIRECTIONS,
    HUMAN,
    POSITION_WEIGHTS,
    ReversiGame,
    SIZE,
    WHITE,
)

PUBLIC_KEYS = {
    "board", "next", "move_count", "legal_moves", "disc_counts", "last_move",
    "last_pass", "status", "recent_moves", "rules", "coordinates",
}

# Standard Othello opening: d4/e5 white, e4/d5 black (row 0 at the top).
OPENING_ROWS = {
    (3, 3): WHITE, (3, 4): BLACK, (4, 3): BLACK, (4, 4): WHITE,
}
OPENING_BLACK_MOVES = [(2, 3), (3, 2), (4, 5), (5, 4)]
OPENING_WHITE_MOVES = [(2, 4), (3, 5), (4, 2), (5, 3)]

# Midgame position (41 stones) where white has exactly one legal corner (7, 0)
# among ten legal moves; the positional evaluation must prefer the corner.
CORNER_BOARD = [
    [0, 0, 0, 1, 0, 2, 0, 1],
    [0, 0, 0, 1, 0, 0, 1, 2],
    [2, 0, 0, 1, 0, 1, 1, 2],
    [0, 2, 1, 1, 1, 1, 1, 2],
    [0, 0, 1, 1, 2, 1, 2, 0],
    [0, 2, 1, 1, 2, 1, 1, 0],
    [0, 2, 2, 2, 2, 2, 0, 1],
    [0, 1, 2, 2, 2, 2, 2, 0],
]

# White can play the X-square (1, 1), which hands black the corner (0, 0);
# (2, 1) and (5, 5) are safe alternatives, so a sensible AI must avoid (1, 1).
GIFT_BOARD = [[0] * SIZE for _ in range(SIZE)]
GIFT_BOARD[2][2], GIFT_BOARD[2][3] = BLACK, WHITE
GIFT_BOARD[3][3] = WHITE
GIFT_BOARD[4][4] = BLACK

# A black move at (0, 7) leaves white with no legal move while black still has
# (4, 7): the server must skip white automatically and hand the turn back.
ADVANCE_AUTOPASS_BOARD = [
    [1, 1, 1, 1, 1, 2, 2, 0],
    [1, 1, 1, 1, 1, 2, 2, 1],
    [2, 1, 2, 1, 2, 2, 2, 1],
    [2, 2, 1, 2, 1, 1, 2, 2],
    [2, 2, 1, 1, 1, 1, 2, 0],
    [2, 2, 2, 1, 1, 2, 2, 2],
    [2, 2, 1, 1, 1, 1, 2, 1],
    [2, 2, 2, 2, 2, 2, 2, 2],
]

# A human move at (7, 7) fills the board but loses the disc count (31:33).
ADVANCE_TERMINAL_BOARD = [
    [2, 2, 2, 2, 2, 2, 2, 2],
    [1, 1, 1, 1, 1, 2, 2, 2],
    [1, 1, 2, 2, 2, 2, 2, 2],
    [1, 1, 1, 2, 2, 2, 2, 2],
    [1, 1, 2, 2, 2, 1, 2, 2],
    [1, 1, 2, 2, 1, 2, 2, 2],
    [1, 1, 2, 2, 2, 2, 2, 2],
    [1, 1, 1, 1, 1, 1, 1, 0],
]

# White to move: its best reply (0, 7) flips six discs and ends the game 35:29.
AI_TERMINAL_BOARD = [
    [1, 1, 1, 1, 1, 2, 2, 0],
    [1, 1, 1, 1, 1, 2, 2, 1],
    [2, 1, 2, 1, 2, 1, 2, 1],
    [2, 2, 1, 2, 1, 1, 1, 1],
    [2, 2, 1, 1, 1, 1, 1, 1],
    [2, 2, 2, 1, 1, 2, 1, 1],
    [2, 2, 1, 1, 1, 1, 2, 1],
    [2, 2, 2, 2, 2, 2, 2, 2],
]

# White to move: after white's reply black has no legal move but white does,
# so the human turn is skipped automatically and white moves again.
AI_HUMAN_PASS_BOARD = [
    [2, 2, 2, 2, 2, 0, 1, 2],
    [2, 2, 2, 2, 2, 1, 1, 1],
    [2, 2, 2, 2, 1, 2, 1, 0],
    [2, 2, 2, 2, 1, 2, 1, 1],
    [2, 2, 1, 2, 2, 2, 1, 1],
    [0, 1, 1, 2, 2, 2, 1, 1],
    [0, 1, 0, 1, 1, 1, 2, 1],
    [0, 0, 1, 0, 1, 0, 2, 2],
]

# White has no legal move at all here, while black can still play (7, 7).
AI_NO_MOVE_BOARD = [
    [1, 1, 1, 2, 2, 2, 2, 2],
    [1, 1, 1, 2, 2, 1, 1, 2],
    [1, 1, 1, 2, 1, 2, 2, 2],
    [1, 1, 2, 2, 1, 1, 2, 2],
    [1, 1, 1, 2, 1, 2, 2, 1],
    [1, 2, 1, 2, 1, 2, 1, 1],
    [1, 2, 2, 1, 1, 1, 2, 2],
    [1, 1, 1, 1, 1, 1, 2, 0],
]

# Full-board endings.  Each "before" board is the final board with (0, 0)
# reopened and (0, 1) turned white; black playing (0, 0) flips exactly (0, 1).
DRAW_FINAL = [
    [1, 1, 1, 2, 1, 2, 1, 2],
    [1, 1, 2, 1, 2, 1, 2, 1],
    [2, 1, 2, 1, 2, 1, 2, 1],
    [2, 1, 2, 1, 2, 1, 2, 1],
    [2, 1, 2, 1, 2, 1, 2, 1],
    [2, 1, 2, 1, 2, 1, 2, 1],
    [2, 1, 2, 1, 2, 1, 2, 1],
    [2, 2, 2, 2, 2, 2, 1, 1],
]
USER_WIN_FINAL = [
    [1, 1, 1, 2, 1, 2, 1, 2],
    [1, 1, 2, 1, 2, 1, 2, 1],
    [2, 1, 2, 1, 2, 1, 2, 1],
    [2, 1, 2, 1, 2, 1, 2, 1],
    [2, 1, 2, 1, 2, 1, 2, 1],
    [2, 1, 2, 1, 2, 1, 2, 1],
    [2, 1, 2, 1, 2, 1, 2, 1],
    [1, 1, 1, 1, 1, 2, 1, 1],
]
BOT_WIN_FINAL = [
    [2, 2, 2, 1, 2, 1, 2, 1],
    [2, 2, 1, 2, 1, 2, 1, 2],
    [2, 2, 1, 2, 1, 2, 1, 2],
    [2, 2, 1, 2, 1, 2, 1, 2],
    [2, 2, 1, 2, 1, 2, 1, 2],
    [2, 2, 1, 2, 1, 2, 1, 2],
    [2, 2, 1, 2, 1, 2, 1, 2],
    [2, 1, 2, 1, 2, 1, 2, 2],
]


async def no_model(*args):
    raise AssertionError("黑白棋的 AI 必须本地决策，不能请求模型")


def empty_board():
    return [[0] * SIZE for _ in range(SIZE)]


def reference_flips(board, row, col, player):
    """Straightforward list-based Othello flip reference for the tests."""
    if player not in (BLACK, WHITE) or board[row][col] != 0:
        return []
    opponent = WHITE if player == BLACK else BLACK
    result = []
    for dr, dc in DIRECTIONS:
        ray = []
        r, c = row + dr, col + dc
        while 0 <= r < SIZE and 0 <= c < SIZE and board[r][c] == opponent:
            ray.append((r, c))
            r, c = r + dr, c + dc
        if ray and 0 <= r < SIZE and 0 <= c < SIZE and board[r][c] == player:
            result.extend(ray)
    return result


def reference_legal(board, player):
    return [(r, c) for r in range(SIZE) for c in range(SIZE)
            if board[r][c] == 0 and reference_flips(board, r, c, player)]


def disc_counts(board):
    return {
        "black": sum(1 for row in board for value in row if value == BLACK),
        "white": sum(1 for row in board for value in row if value == WHITE),
    }


def expected_status(board):
    counts = disc_counts(board)
    if counts["black"] > counts["white"]:
        return "user_won"
    if counts["white"] > counts["black"]:
        return "bot_won"
    return "draw"


def reopen_corner(board):
    """Turn a full final board into a one-move-from-over position."""
    before = [row[:] for row in board]
    assert before[0][0] == BLACK and before[0][1] == BLACK
    before[0][0], before[0][1] = 0, WHITE
    return before


def reopen_white_corner(board):
    """One-move-from-over position for white: white plays (0, 0), flipping (0, 1)."""
    before = [row[:] for row in board]
    assert before[0][0] == WHITE and before[0][1] == WHITE and before[0][2] == WHITE
    before[0][0], before[0][1] = 0, BLACK
    return before


def swap_colors(board):
    """Colour-swapped copy: gives the human side the same tactical chances."""
    return [[0 if value == 0 else 3 - value for value in row] for row in board]


def hint_move(facts):
    match = re.search(r"第 (\d+) 行第 (\d+) 列", facts)
    assert match, f"hint 没有给出可用的落点：{facts}"
    return int(match.group(1)) - 1, int(match.group(2)) - 1


class ReversiBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.game = ReversiGame()
        self.data = self.game.start({}, random.Random(1))

    # ------------------------------------------------------------------ helpers
    def configured(self, board, next_turn="human"):
        data = self.game.start({}, random.Random(2))
        data["board"] = [row[:] for row in board]
        data["next"] = next_turn
        moves = []
        for row in range(SIZE):
            for col in range(SIZE):
                player = board[row][col]
                if player in (BLACK, WHITE):
                    moves.append({"player": player, "row": row, "col": col, "flipped": []})
        data["moves"] = moves
        return data

    def random_position(self, rng, plies):
        """Play random legal stones (passes included) and return the data dict."""
        data = self.game.start({}, rng)
        next_player = BLACK
        for _ in range(plies):
            legal = self.game.legal_moves(data["board"], next_player)
            if not legal:
                other = WHITE if next_player == BLACK else BLACK
                if not self.game.legal_moves(data["board"], other):
                    break
                next_player = other
                continue
            row, col = rng.choice(legal)
            flipped = self.game.flips_for(data["board"], row, col, next_player)
            self.game._place(data, row, col, next_player, flipped)
            next_player = WHITE if next_player == BLACK else BLACK
        data["next"] = "human" if next_player == BLACK else "ai"
        data["status"] = "playing"
        return data


class ReversiContractTests(ReversiBase):
    def test_contract_metadata_controls_and_opening(self):
        game = self.game
        self.assertIsInstance(game, Game)
        self.assertEqual(game.category, BOARD_GAMES)
        self.assertEqual(game.name, "黑白棋")
        self.assertEqual(game.short_name, "黑白棋")
        self.assertEqual(game.web_script, "games/reversi.js")
        self.assertEqual(len(game.icon), 1)
        self.assertEqual(game.duration, "5–15 分钟")
        required = {"黑白棋", "翻转棋", "奥赛罗", "reversi", "othello"}
        self.assertTrue(required.issubset(game.aliases))
        self.assertTrue(game.companion_speech)
        self.assertEqual(set(game.player_roles), {"human", "ai"})
        self.assertEqual(game.controls(self.data), {
            "type": "custom", "again_label": "再来一局", "concede_label": "结束本局",
        })
        instructions = game.instructions(self.data)
        for phrase in ("8×8", "黑子", "白子", "夹住", "翻转", "跳过", "角位", "和棋"):
            self.assertIn(phrase, instructions)
        opening = game.opening(self.data)
        self.assertFalse(opening.finished)
        for phrase in ("黑子", "先手", "白子", "后手", "8×8", "四枚", "跳过", "和棋"):
            self.assertIn(phrase, opening.facts)
        self.assertGreaterEqual(len(game.quick_messages), 2)
        for pair in game.quick_messages:
            self.assertEqual(len(pair), 2)
            self.assertTrue(all(isinstance(item, str) and item.strip() for item in pair))
        # Classic positional knowledge: corners are gold, X/C squares are risky.
        self.assertGreater(POSITION_WEIGHTS[0][0], POSITION_WEIGHTS[3][3])
        self.assertLess(POSITION_WEIGHTS[1][1], 0)
        self.assertLess(POSITION_WEIGHTS[0][1], 0)
        self.assertLess(POSITION_WEIGHTS[1][0], 0)

    def test_start_state_is_standard_central_cross_and_public_allowlist(self):
        game, data = self.game, self.data
        board = data["board"]
        self.assertEqual(len(board), SIZE)
        self.assertTrue(all(len(row) == SIZE for row in board))
        for row in range(SIZE):
            for col in range(SIZE):
                expected = OPENING_ROWS.get((row, col), 0)
                self.assertEqual(board[row][col], expected, f"({row}, {col}) 初始棋子不对")
        self.assertEqual(game.disc_counts(board), {"black": 2, "white": 2})
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["moves"], [])
        self.assertIsNone(data.get("last_pass"))
        self.assertEqual(game.legal_moves(board, BLACK), OPENING_BLACK_MOVES)
        self.assertEqual(game.legal_moves(board, WHITE), OPENING_WHITE_MOVES)
        # A different white placement never leaks into black's legal list.
        self.assertNotIn((2, 4), game.legal_moves(board, BLACK))

        view = game.public(data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertEqual(view["board"], board)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["move_count"], 0)
        self.assertEqual(view["status"], "playing")
        self.assertIsNone(view["last_move"])
        self.assertIsNone(view["last_pass"])
        self.assertEqual(view["disc_counts"], {"black": 2, "white": 2})
        self.assertEqual(
            {(item["row"], item["col"]) for item in view["legal_moves"]},
            set(OPENING_BLACK_MOVES),
        )
        self.assertTrue(all(set(item) == {"row", "col"} for item in view["legal_moves"]))
        self.assertEqual(view["recent_moves"], [])
        self.assertEqual(view["rules"], game.instructions(data))
        self.assertIn("行", view["coordinates"])
        self.assertIn("列", view["coordinates"])
        self.assertEqual(game.public(data, viewer="ai"), game.public(data, viewer="human"))

    def test_public_never_leaks_private_state_and_returns_copies(self):
        game, data = self.game, self.data
        data["ai_debug"] = {"nodes": 4999, "search": "secret-minimax-tree", "rng": 12345}
        data["secret_seed"] = 987654
        game.advance(data, json.dumps({"row": 2, "col": 3}), random.Random(1))
        view = game.public(data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        serialized = json.dumps(view, ensure_ascii=False)
        for leaked in ("ai_debug", "secret_seed", "secret-minimax-tree", "nodes", "4999", "987654", "search"):
            self.assertNotIn(leaked, serialized)
        for forbidden in ("moves", "bitboards", "score", "node_limit", "depth", "last_pass_history"):
            self.assertNotIn(forbidden, view)
        self.assertEqual(set(view["last_move"]), {"player", "row", "col", "flipped"})
        self.assertEqual(view["last_move"], {
            "player": 1, "row": 2, "col": 3,
            "flipped": [{"row": 3, "col": 3}],
        })
        self.assertTrue(all(set(item) == {"row", "col"} for item in view["last_move"]["flipped"]))
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["legal_moves"], [])
        self.assertEqual(view["move_count"], 1)
        self.assertEqual(view["disc_counts"], {"black": 4, "white": 1})
        self.assertEqual(len(view["recent_moves"]), 1)
        move = view["recent_moves"][0]
        self.assertEqual(move["actor"], "human")
        self.assertEqual(move["piece"], "黑子")
        self.assertEqual(move["flipped"], 1)
        for forbidden in ("nodes", "score", "bitboards", "depth"):
            self.assertNotIn(forbidden, move)

        snapshot = copy.deepcopy(data)
        view["board"][0][0] = 99
        view["legal_moves"].append({"row": 0, "col": 0})
        view["disc_counts"]["black"] = 99
        view["last_move"]["col"] = 0
        view["last_move"]["flipped"].clear()
        view["recent_moves"].clear()
        view["recent_moves"].append({"actor": "ai"})
        view["rules"] = "changed"
        self.assertEqual(data, snapshot)

    def test_restart_returns_fresh_independent_state(self):
        game, data = self.game, self.data
        game.advance(data, json.dumps({"row": 2, "col": 3}), random.Random(1))
        previous_view = game.public(data)
        view_snapshot = copy.deepcopy(previous_view)
        data["board"][0][0] = 1  # dirt that must not survive a restart
        data["ai_debug"] = {"tree": "do not carry"}
        fresh = game.restart({}, random.Random(9), previous_view)
        self.assertEqual(fresh["board"], game.start({}, random.Random(10))["board"])
        self.assertEqual(disc_counts(fresh["board"]), {"black": 2, "white": 2})
        self.assertEqual(fresh["next"], "human")
        self.assertEqual(fresh["moves"], [])
        self.assertEqual(fresh["status"], "playing")
        self.assertIsNone(fresh.get("last_pass"))
        self.assertEqual(game.public(fresh)["move_count"], 0)
        self.assertEqual(game.public(fresh)["legal_moves"],
                         [{"row": r, "col": c} for r, c in OPENING_BLACK_MOVES])
        self.assertNotIn("ai_debug", fresh)
        self.assertEqual(previous_view, view_snapshot)
        # The new board is independent from the old room and the old view.
        fresh["board"][0][0] = 1
        fresh["moves"].append({"player": 1, "row": 0, "col": 0, "flipped": []})
        self.assertEqual(previous_view["board"][0][0], 0)
        self.assertEqual(game.public(fresh)["move_count"], 1)
        self.assertEqual(game.restart({}, random.Random(3), None)["status"], "playing")


class ReversiRuleTests(ReversiBase):
    def test_initial_position_and_eight_direction_flips(self):
        game = self.game
        self.assertEqual(game.legal_moves(self.data["board"], BLACK), OPENING_BLACK_MOVES)
        self.assertEqual(len(DIRECTIONS), 8)
        for dr, dc in DIRECTIONS:
            with self.subTest(direction=(dr, dc)):
                board = empty_board()
                far = (4 + 3 * dr, 4 + 3 * dc)
                first = (4 + dr, 4 + dc)
                second = (4 + 2 * dr, 4 + 2 * dc)
                board[far[0]][far[1]] = BLACK
                board[first[0]][first[1]] = WHITE
                board[second[0]][second[1]] = WHITE
                self.assertEqual(game.flips_for(board, 4, 4, BLACK), [first, second])
                self.assertEqual(reference_flips(board, 4, 4, BLACK), [first, second])
                self.assertIn((4, 4), game.legal_moves(board, BLACK))
                data = self.configured(board, "human")
                turn = game.advance(data, json.dumps({"row": 4, "col": 4}), random.Random(1))
                self.assertEqual(data["board"][4][4], BLACK)
                self.assertEqual(data["board"][first[0]][first[1]], BLACK)
                self.assertEqual(data["board"][second[0]][second[1]], BLACK)
                self.assertEqual(data["moves"][-1]["flipped"],
                                 [{"row": first[0], "col": first[1]},
                                  {"row": second[0], "col": second[1]}])
                self.assertEqual(disc_counts(data["board"]), {"black": 4, "white": 0})
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "user_won")

    def test_corner_and_edge_rays_never_wrap(self):
        game = self.game
        board = empty_board()
        board[0][1], board[0][2] = WHITE, BLACK          # legal: flip (0, 1)
        board[0][7], board[0][6] = WHITE, BLACK          # leftwards wrap trap
        board[7][0], board[6][0] = WHITE, BLACK          # upwards wrap trap
        board[1][7], board[2][6] = WHITE, BLACK          # down-left wrap trap
        self.assertEqual(game.flips_for(board, 0, 0, BLACK), [(0, 1)])
        self.assertEqual(reference_flips(board, 0, 0, BLACK), [(0, 1)])
        self.assertEqual(game.legal_moves(board, BLACK), [(0, 0)])
        data = self.configured(board, "human")
        game.advance(data, json.dumps({"row": 0, "col": 0}), random.Random(1))
        self.assertEqual(data["board"][0][1], BLACK)
        self.assertEqual(data["board"][0][7], WHITE)
        self.assertEqual(data["board"][7][0], WHITE)
        self.assertEqual(data["board"][1][7], WHITE)
        self.assertEqual(len(data["moves"][-1]["flipped"]), 1)

    def test_multi_direction_corner_flip(self):
        board = empty_board()
        board[0][1], board[0][2] = WHITE, BLACK
        board[1][0], board[2][0] = WHITE, BLACK
        board[1][1], board[2][2] = WHITE, BLACK
        flipped = self.game.flips_for(board, 0, 0, BLACK)
        self.assertEqual(set(flipped), {(0, 1), (1, 0), (1, 1)})
        self.assertEqual(len(flipped), len(set(flipped)))
        self.assertEqual(flipped, reference_flips(board, 0, 0, BLACK))

    def test_legal_moves_and_flips_match_reference_on_random_positions(self):
        game = self.game
        checked = 0
        for seed in range(14):
            rng = random.Random(seed + 3100)
            data = self.random_position(rng, rng.randint(4, 50))
            board = data["board"]
            for player in (BLACK, WHITE):
                self.assertEqual(game.legal_moves(board, player), reference_legal(board, player),
                                 f"seed={seed} player={player}")
                for row in range(SIZE):
                    for col in range(SIZE):
                        if board[row][col] == 0:
                            self.assertEqual(game.flips_for(board, row, col, player),
                                             reference_flips(board, row, col, player))
                checked += 1
        self.assertGreaterEqual(checked, 20)

    def test_placements_without_a_flip_are_rejected_without_mutation(self):
        game, data = self.game, self.data
        board = data["board"]
        self.assertEqual(game.flips_for(board, 0, 0, BLACK), [])
        self.assertEqual(game.flips_for(board, 2, 2, BLACK), [])  # adjacent white, no own stone behind
        self.assertEqual(game.flips_for(board, 3, 3, BLACK), [])  # occupied
        self.assertEqual(game.flips_for(board, 2, 3, WHITE), [])  # not white's turn / no bracket
        for payload in ('{"row": 0, "col": 0}', '{"row": 2, "col": 2}',
                        '{"row": 7, "col": 7}', '{"row": 3, "col": 3}'):
            with self.subTest(payload=payload):
                before = copy.deepcopy(data)
                turn = game.advance(data, payload, random.Random(1))
                self.assertFalse(turn.finished)
                self.assertTrue(turn.generated)
                self.assertTrue(turn.facts)
                self.assertEqual(data, before)
        self.assertEqual(game.public(data)["move_count"], 0)
        self.assertEqual(game.public(data)["legal_moves"],
                         [{"row": r, "col": c} for r, c in OPENING_BLACK_MOVES])

    async def test_human_move_flips_switches_turn_and_ai_replies(self):
        game, data = self.game, self.data
        turn = game.advance(data, json.dumps({"row": 2, "col": 3}), random.Random(1))
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn("翻转了 1 枚白子", turn.facts)
        self.assertEqual(data["board"][2][3], BLACK)
        self.assertEqual(data["board"][3][3], BLACK)
        self.assertEqual(data["board"][3][4], BLACK)
        self.assertEqual(data["board"][4][3], BLACK)
        self.assertEqual(data["board"][4][4], WHITE)
        self.assertEqual(disc_counts(data["board"]), {"black": 4, "white": 1})
        self.assertEqual(data["next"], "ai")
        self.assertIsNone(data.get("last_pass"))
        view = game.public(data)
        self.assertEqual(view["move_count"], 1)
        self.assertEqual(view["legal_moves"], [])
        self.assertEqual(view["last_move"], {
            "player": 1, "row": 2, "col": 3, "flipped": [{"row": 3, "col": 3}],
        })
        self.assertEqual(game.ai_delay(data), game.AI_DELAY)

        before = copy.deepcopy(data["board"])
        legal_white = game.legal_moves(before, WHITE)
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        chosen = data["moves"][-1]
        self.assertEqual(chosen["player"], 2)
        self.assertIn((chosen["row"], chosen["col"]), legal_white)
        expected_flips = game.flips_for(before, chosen["row"], chosen["col"], WHITE)
        self.assertEqual(chosen["flipped"], [{"row": r, "col": c} for r, c in expected_flips])
        self.assertEqual(data["board"][chosen["row"]][chosen["col"]], WHITE)
        for r, c in expected_flips:
            self.assertEqual(before[r][c], BLACK)
            self.assertEqual(data["board"][r][c], WHITE)
        self.assertEqual(disc_counts(data["board"])["white"], 1 + 1 + len(expected_flips))
        self.assertEqual(data["next"], "human")
        self.assertIsNone(data.get("last_pass"))
        view = game.public(data)
        self.assertEqual(view["move_count"], 2)
        self.assertEqual(view["last_move"]["player"], 2)
        self.assertEqual(view["last_move"]["row"], chosen["row"])
        self.assertEqual(view["last_move"]["col"], chosen["col"])
        self.assertEqual(view["legal_moves"],
                         [{"row": r, "col": c} for r, c in game.legal_moves(data["board"], HUMAN)])
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["status"], "playing")
        self.assertEqual(len(view["recent_moves"]), 2)
        self.assertEqual([move["actor"] for move in view["recent_moves"]], ["human", "ai"])
        self.assertIsNone(game.ai_delay(data))

    def test_payload_aliases_are_accepted(self):
        variants = [
            '{"row": 2, "col": 3}',
            '  { "col": 3, "row": 2 }  ',
            '{"move": [2, 3]}',
            '{"move": {"row": 2, "col": 3}}',
            '{"move": {"r": 2, "c": 3}}',
            '{"r": 2, "c": 3}',
            {"row": 2, "col": 3},
        ]
        for payload in variants:
            with self.subTest(payload=payload):
                data = self.game.start({}, random.Random(1))
                turn = self.game.advance(data, payload, random.Random(1))
                self.assertFalse(turn.finished)
                self.assertEqual(data["board"][2][3], BLACK)
                self.assertEqual(data["board"][3][3], BLACK)
                self.assertEqual(data["next"], "ai")
                self.assertEqual(len(data["moves"]), 1)

    def test_invalid_payloads_do_not_change_state(self):
        game, data = self.game, self.data
        invalid = [
            "", "   ", "not json", "3", "[]", "null", "[2, 3]", '"row 2 col 3"',
            '{"row": -1, "col": 2}', '{"row": 8, "col": 2}', '{"row": 2, "col": -1}',
            '{"row": 2, "col": 8}', '{"row": 99, "col": 99}',
            '{"row": "2", "col": 3}', '{"row": 2, "col": "3"}',
            '{"row": 2.0, "col": 3}', '{"row": 2.5, "col": 3}',
            '{"row": true, "col": 3}', '{"row": false, "col": 3}',
            '{"row": null, "col": 3}', '{"row": 2, "col": null}',
            '{"row": 2}', '{"col": 3}', "{}", '{"x": 2, "y": 3}',
            '{"row": 2, "col": 3, "player": 2}', '{"row": 2, "col": 3, "extra": 1}',
            '{"move": [2]}', '{"move": [2, 3, 4]}', '{"move": "d3"}', '{"move": [true, 3]}',
            '{"move": [2.0, 3]}', '{"move": {"row": 2}}', '{"move": {"row": 2, "col": 3, "x": 1}}',
            '{"move": null}', '{"r": 2}', '{"r": 2, "c": 3, "z": 0}',
            "[]", "true", "false", "1", "{}", None, 7, 2.5, ["a"], {"row": "2", "col": "3"},
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                before = copy.deepcopy(data)
                turn = game.advance(data, payload, random.Random(1))
                self.assertFalse(turn.finished)
                self.assertTrue(turn.generated)
                self.assertTrue(turn.facts)
                self.assertEqual(data, before)
        self.assertEqual(game.public(data)["move_count"], 0)
        self.assertEqual(game.public(data)["legal_moves"],
                         [{"row": r, "col": c} for r, c in OPENING_BLACK_MOVES])
        # A valid move still works afterwards.
        game.advance(data, '{"row": 2, "col": 3}', random.Random(1))
        self.assertEqual(game.public(data)["move_count"], 1)

    def test_out_of_turn_and_finished_games_do_not_mutate(self):
        game, data = self.game, self.data
        game.advance(data, json.dumps({"row": 2, "col": 3}), random.Random(1))
        after_human = copy.deepcopy(data)
        # It is white's turn now: a "human" move must be refused untouched.
        turn = game.advance(data, json.dumps({"row": 5, "col": 4}), random.Random(1))
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(data, after_human)
        # A human turn while the board is waiting for AI is also refused.
        data["next"] = "ai"
        before = copy.deepcopy(data)
        game.advance(data, json.dumps({"row": 2, "col": 3}), random.Random(1))
        self.assertEqual(data, before)

        terminal = self.configured(ADVANCE_TERMINAL_BOARD, "human")
        turn = game.advance(terminal, json.dumps({"row": 7, "col": 7}), random.Random(1))
        self.assertTrue(turn.finished)
        frozen = copy.deepcopy(terminal)
        later = game.advance(terminal, json.dumps({"row": 7, "col": 7}), random.Random(1))
        self.assertTrue(later.generated)
        self.assertEqual(terminal, frozen)
        self.assertEqual(game.public(terminal)["legal_moves"], [])
        self.assertIsNone(game.ai_delay(terminal))

    async def test_ai_passes_when_white_has_no_legal_move(self):
        game = self.game
        data = self.configured(AI_NO_MOVE_BOARD, "ai")
        self.assertEqual(game.legal_moves(data["board"], WHITE), [])
        self.assertEqual(game.legal_moves(data["board"], BLACK), [(7, 7)])
        before = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn("跳过这一手", turn.facts)
        self.assertEqual(data["board"], before["board"])
        self.assertEqual(len(data["moves"]), len(before["moves"]))
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["last_pass"], "ai")
        self.assertIsNone(game.ai_delay(data))
        view = game.public(data)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["last_pass"], "ai")
        self.assertEqual(view["legal_moves"], [{"row": 7, "col": 7}])
        # The human can now fill the last square and finish the game.
        final = await self._human_plays_last(data)
        self.assertTrue(final.finished)
        self.assertEqual(final.outcome, expected_status(data["board"]))
        self.assertIsNone(game.ai_delay(data))

    async def _human_plays_last(self, data):
        legal = self.game.legal_moves(data["board"], BLACK)
        self.assertEqual(len(legal), 1)
        row, col = legal[0]
        return self.game.advance(data, json.dumps({"row": row, "col": col}), random.Random(1))

    def test_advance_auto_passes_ai_and_human_continues(self):
        game = self.game
        data = self.configured(ADVANCE_AUTOPASS_BOARD, "human")
        self.assertEqual(game.legal_moves(data["board"], BLACK), [(0, 7), (4, 7)])
        turn = game.advance(data, json.dumps({"row": 0, "col": 7}), random.Random(1))
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn("跳过这一手", turn.facts)
        self.assertIn("翻转了 4 枚白子", turn.facts)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["last_pass"], "ai")
        self.assertEqual(game.legal_moves(data["board"], WHITE), [])
        self.assertEqual(game.legal_moves(data["board"], BLACK), [(4, 7)])
        self.assertEqual(game.disc_counts(data["board"]), {"black": 33, "white": 30})
        view = game.public(data)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["last_pass"], "ai")
        self.assertEqual(view["legal_moves"], [{"row": 4, "col": 7}])
        self.assertEqual(view["last_move"]["flipped"], [
            {"row": 0, "col": 6}, {"row": 0, "col": 5}, {"row": 1, "col": 6}, {"row": 2, "col": 5},
        ])
        self.assertIsNone(game.ai_delay(data))

        # The only remaining move ends the game by disc count (39:25, human wins).
        turn = game.advance(data, json.dumps({"row": 4, "col": 7}), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("终局盘点", turn.facts)
        self.assertIn("你以 39 比 25 赢下这局", turn.facts)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(game.disc_counts(data["board"]), {"black": 39, "white": 25})
        self.assertEqual(game.public(data)["legal_moves"], [])
        self.assertIsNone(game.public(data)["last_pass"])
        self.assertIsNone(game.ai_delay(data))

    async def test_ai_move_auto_passes_human_and_keeps_ai_turn(self):
        game = self.game
        data = self.configured(AI_HUMAN_PASS_BOARD, "ai")
        self.assertIn((2, 7), game.legal_moves(data["board"], WHITE))
        before_moves = len(data["moves"])
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn("跳过你的回合", turn.facts)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["last_pass"], "human")
        self.assertEqual(len(data["moves"]), before_moves + 1)
        self.assertEqual(data["moves"][-1]["player"], 2)
        self.assertEqual(game.legal_moves(data["board"], BLACK), [])
        self.assertNotEqual(game.legal_moves(data["board"], WHITE), [])
        view = game.public(data)
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["last_pass"], "human")
        self.assertEqual(view["legal_moves"], [])
        self.assertEqual(view["move_count"], before_moves + 1)
        self.assertEqual(view["last_move"]["player"], 2)
        self.assertEqual(game.ai_delay(data), game.AI_DELAY)

        # The scheduler calls ai_turn again: white plays on until human can move.
        moves_before = len(data["moves"])
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.generated)
        self.assertEqual(len(data["moves"]), moves_before + 1)
        self.assertEqual(data["moves"][-1]["player"], 2)
        if not turn.finished:
            self.assertIn(data["next"], ("human", "ai"))
            if data["next"] == "human":
                self.assertNotEqual(game.legal_moves(data["board"], BLACK), [])
                self.assertIsNone(data["last_pass"])

    async def test_terminal_signals_for_human_ai_and_both_no_moves(self):
        game = self.game
        # 1) Human fills the board but loses by disc count: 31:33.
        data = self.configured(ADVANCE_TERMINAL_BOARD, "human")
        turn = game.advance(data, json.dumps({"row": 7, "col": 7}), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("终局盘点", turn.facts)
        self.assertIn("我以 33 比 31 拿下这局", turn.facts)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(game.disc_counts(data["board"]), {"black": 31, "white": 33})
        self.assertIn(data["next"], ("human", "ai"))
        self.assertEqual(game.public(data)["legal_moves"], [])
        self.assertEqual(game.public(data)["status"], "bot_won")
        self.assertEqual(game.public(data)["last_pass"], None)
        self.assertIsNone(game.ai_delay(data))
        self.assertEqual(game.scene_details(game.public(data))["status"], "bot_won")

        # 2) AI fills the board and wins with a corner move: 35:29.
        data = self.configured(AI_TERMINAL_BOARD, "ai")
        self.assertEqual(game.legal_moves(data["board"], WHITE), [(0, 7)])
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("终局盘点", turn.facts)
        self.assertIn("我以 35 比 29 拿下这局", turn.facts)
        self.assertEqual(data["moves"][-1]["row"], 0)
        self.assertEqual(data["moves"][-1]["col"], 7)
        self.assertEqual(len(data["moves"][-1]["flipped"]), 6)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(game.disc_counts(data["board"]), {"black": 29, "white": 35})
        self.assertEqual(game.public(data)["legal_moves"], [])
        self.assertIsNone(game.ai_delay(data))
        self.assertEqual(game.scene_details(game.public(data))["status"], "bot_won")

    async def test_full_board_disc_count_decides_user_win_bot_win_and_draw(self):
        game = self.game
        # --- user win: 37:27 after black plays (0, 0) and flips exactly (0, 1).
        before = reopen_corner(USER_WIN_FINAL)
        self.assertEqual(game.flips_for(before, 0, 0, BLACK), [(0, 1)])
        self.assertEqual(game.legal_moves(before, BLACK), [(0, 0)])
        data = self.configured(before, "human")
        self.assertEqual(game.public(data)["legal_moves"], [{"row": 0, "col": 0}])
        turn = game.advance(data, json.dumps({"row": 0, "col": 0}), random.Random(1))
        self.assertEqual(data["board"], USER_WIN_FINAL)
        self.assertEqual(game.disc_counts(data["board"]), {"black": 37, "white": 27})
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(turn.feeling, "impressed")
        self.assertIn("你以 37 比 27 赢下这局", turn.facts)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(game.public(data)["status"], "user_won")
        self.assertEqual(game.public(data)["disc_counts"], {"black": 37, "white": 27})
        self.assertEqual(game.public(data)["legal_moves"], [])
        self.assertIsNone(game.ai_delay(data))

        # --- draw: 32:32 after black plays (0, 0) and flips exactly (0, 1).
        before = reopen_corner(DRAW_FINAL)
        self.assertEqual(game.flips_for(before, 0, 0, BLACK), [(0, 1)])
        self.assertEqual(game.legal_moves(before, BLACK), [(0, 0)])
        data = self.configured(before, "human")
        turn = game.advance(data, json.dumps({"row": 0, "col": 0}), random.Random(1))
        self.assertEqual(data["board"], DRAW_FINAL)
        self.assertEqual(game.disc_counts(data["board"]), {"black": 32, "white": 32})
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertEqual(turn.feeling, "relaxed")
        self.assertIn("这局和棋", turn.facts)
        self.assertEqual(data["status"], "draw")
        self.assertEqual(game.public(data)["status"], "draw")
        self.assertEqual(game.public(data)["legal_moves"], [])
        self.assertIsNone(game.ai_delay(data))

        # --- bot win: 39:25 after white plays the corner (0, 0).
        before = reopen_white_corner(BOT_WIN_FINAL)
        self.assertEqual(game.flips_for(before, 0, 0, WHITE), [(0, 1)])
        self.assertEqual(game.legal_moves(before, WHITE), [(0, 0)])
        data = self.configured(before, "ai")
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertEqual(data["board"], BOT_WIN_FINAL)
        self.assertEqual(game.disc_counts(data["board"]), {"black": 24, "white": 40})
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("我以 40 比 24 拿下这局", turn.facts)
        self.assertEqual(data["board"][0][0], WHITE)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(game.public(data)["status"], "bot_won")
        self.assertEqual(game.public(data)["legal_moves"], [])
        self.assertIsNone(game.ai_delay(data))

    async def test_ai_turn_and_hint_are_inert_out_of_turn_or_after_finish(self):
        game, data = self.game, self.data
        before = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertTrue(turn.facts)
        self.assertEqual(data, before)
        self.assertIsNone(game.ai_delay(data))

        game.advance(data, json.dumps({"row": 2, "col": 3}), random.Random(1))
        thinking = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), no_model)
        after_ai = copy.deepcopy(data)
        self.assertNotEqual(data, thinking)
        self.assertEqual(data["next"], "human")
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertEqual(data, after_ai)

        game.concede(data)
        frozen = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.generated)
        self.assertEqual(data, frozen)
        self.assertIsNone(game.ai_delay(data))


class ReversiAITests(ReversiBase):
    async def test_ai_takes_an_available_corner(self):
        game = self.game
        data = self.configured(CORNER_BOARD, "ai")
        legal = game.legal_moves(data["board"], WHITE)
        corners = [move for move in legal if move in CORNER_CELLS]
        self.assertEqual(corners, [(7, 0)])
        self.assertGreaterEqual(len(legal), 8)
        self.assertNotIn((0, 0), legal)
        row, col, score, nodes = game.best_move(data["board"], WHITE)
        self.assertEqual((row, col), (7, 0))
        self.assertIsInstance(score, int)
        self.assertGreaterEqual(nodes, 1)
        self.assertLessEqual(nodes, game.NODE_LIMIT)
        self.assertEqual(game.best_move(data["board"], WHITE, max_depth=1)[0:2], (7, 0))

        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.generated)
        self.assertEqual(data["moves"][-1]["player"], 2)
        self.assertEqual((data["moves"][-1]["row"], data["moves"][-1]["col"]), (7, 0))
        self.assertEqual(data["board"][7][0], WHITE)
        self.assertEqual(data["board"][7][1], WHITE)  # (7, 1) was flipped
        # The corner can never be flipped back.
        self.assertIn("角位", turn.facts)
        self.assertEqual(game.public(data)["last_move"]["player"], 2)

    async def test_ai_avoids_gifting_a_corner(self):
        game = self.game
        data = self.configured(GIFT_BOARD, "ai")
        legal = game.legal_moves(data["board"], WHITE)
        self.assertEqual(set(legal), {(1, 1), (2, 1), (5, 5)})
        # Playing the X-square (1, 1) would let black take the corner (0, 0).
        gifting_board = [row[:] for row in data["board"]]
        for r, c in game.flips_for(gifting_board, 1, 1, WHITE):
            gifting_board[r][c] = WHITE
        gifting_board[1][1] = WHITE
        self.assertEqual(game.legal_moves(gifting_board, BLACK), [(0, 0)])
        safe = []
        for row, col in legal:
            board = [line[:] for line in data["board"]]
            for r, c in game.flips_for(board, row, col, WHITE):
                board[r][c] = WHITE
            board[row][col] = WHITE
            if not any(move in CORNER_CELLS for move in game.legal_moves(board, BLACK)):
                safe.append((row, col))
        self.assertEqual(set(safe), {(2, 1), (5, 5)})

        row, col, _score, _nodes = game.best_move(data["board"], WHITE)
        self.assertIn((row, col), safe)
        self.assertNotEqual((row, col), (1, 1))
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertTrue(turn.generated)
        chosen = data["moves"][-1]
        self.assertIn((chosen["row"], chosen["col"]), safe)
        self.assertEqual(data["board"][0][0], 0)
        self.assertEqual(data["board"][1][1], 0)
        black_corners = [move for move in game.legal_moves(data["board"], BLACK) if move in CORNER_CELLS]
        self.assertEqual(black_corners, [])

    async def test_ai_only_plays_legal_moves_and_games_finish(self):
        game = self.game
        outcomes = []
        for seed in range(3):
            rng = random.Random(2024 + seed)
            data = game.start({}, rng)
            history = []
            human_passes = 0
            ai_passes = 0
            for _ in range(140):
                if data["status"] != "playing":
                    break
                if data["next"] == "human":
                    view = game.public(data)
                    legal = [(item["row"], item["col"]) for item in view["legal_moves"]]
                    self.assertTrue(legal, "轮到人类时服务端应已处理跳过，legal_moves 不能为空")
                    self.assertEqual(legal, game.legal_moves(data["board"], BLACK))
                    move = rng.choice(legal)
                    before_board = [line[:] for line in data["board"]]
                    before_count = len(data["moves"])
                    turn = game.advance(data, json.dumps({"row": move[0], "col": move[1]}), rng)
                    self.assertEqual(len(data["moves"]), before_count + 1)
                    logged = data["moves"][-1]
                    self.assertEqual(logged["player"], 1)
                    self.assertEqual((logged["row"], logged["col"]), move)
                    expected_flips = game.flips_for(before_board, move[0], move[1], BLACK)
                    self.assertEqual([(f["row"], f["col"]) for f in logged["flipped"]], expected_flips)
                    for r, c in expected_flips:
                        self.assertEqual(data["board"][r][c], BLACK)
                    # total stones always grows by exactly one
                    self.assertEqual(sum(1 for row in data["board"] for v in row if v),
                                     len(data["moves"]) + 4)
                    if data["last_pass"] == "ai":
                        ai_passes += 1
                        self.assertEqual(data["next"], "human")
                        self.assertEqual(game.legal_moves(data["board"], WHITE), [])
                        self.assertTrue(game.legal_moves(data["board"], BLACK))
                    if turn.finished:
                        self.assertEqual(turn.outcome, data["status"])
                else:
                    before_board = [line[:] for line in data["board"]]
                    legal_white = game.legal_moves(before_board, WHITE)
                    before_count = len(data["moves"])
                    turn = await game.ai_turn(data, rng, no_model)
                    self.assertTrue(turn.generated)
                    if legal_white:
                        logged = data["moves"][-1]
                        self.assertEqual(len(data["moves"]), before_count + 1)
                        self.assertEqual(logged["player"], 2)
                        self.assertIn((logged["row"], logged["col"]), legal_white)
                        self.assertEqual(data["board"][logged["row"]][logged["col"]], WHITE)
                        expected_flips = game.flips_for(before_board, logged["row"], logged["col"], WHITE)
                        self.assertEqual([(f["row"], f["col"]) for f in logged["flipped"]], expected_flips)
                        for r, c in expected_flips:
                            self.assertEqual(before_board[r][c], BLACK)
                            self.assertEqual(data["board"][r][c], WHITE)
                        if not turn.finished and data["next"] == "ai":
                            self.assertEqual(data["last_pass"], "human")
                            human_passes += 1
                            self.assertEqual(game.legal_moves(data["board"], BLACK), [])
                            self.assertNotEqual(game.legal_moves(data["board"], WHITE), [])
                        elif not turn.finished:
                            self.assertEqual(data["next"], "human")
                            self.assertIsNone(data["last_pass"])
                            self.assertNotEqual(game.legal_moves(data["board"], BLACK), [])
                    else:
                        self.assertEqual(len(data["moves"]), before_count)
                        self.assertEqual(data["board"], before_board)
                        self.assertFalse(turn.finished)
                        self.assertEqual(data["next"], "human")
                        self.assertEqual(data["last_pass"], "ai")
                    self.assertEqual(sum(1 for row in data["board"] for v in row if v),
                                     len(data["moves"]) + 4)
                if turn.finished:
                    self.assertEqual(turn.outcome, data["status"])
                    self.assertIn(turn.outcome, ("user_won", "bot_won", "draw"))
                    self.assertIn("终局盘点", turn.facts)
                    self.assertEqual(game.public(data)["legal_moves"], [])
                    self.assertIsNone(game.ai_delay(data))
                    break
            else:
                self.fail("黑白棋对局在 140 步内仍未结束")
            self.assertEqual(data["status"], expected_status(data["board"]))
            history.append((data["status"], len(data["moves"]), human_passes, ai_passes))
            outcomes.append(data["status"])
        self.assertGreaterEqual(sum(1 for item in outcomes if item == "bot_won"), 1)
        self.assertEqual(sum(1 for item in outcomes if item == "user_won"), 0,
                         "本地 AI 对随机玩家不应输棋")

    async def test_ai_search_is_bounded_fast_pure_and_deterministic(self):
        game = self.game
        self.assertGreaterEqual(game.SEARCH_DEPTH, 4)
        self.assertLessEqual(game.SEARCH_DEPTH, 6)
        self.assertGreaterEqual(game.NODE_LIMIT, 1000)
        self.assertLessEqual(game.NODE_LIMIT, 8000)
        self.assertGreaterEqual(game.TIME_LIMIT, 0.2)
        self.assertLessEqual(game.TIME_LIMIT, 1.5)
        self.assertTrue(0.2 <= game.AI_DELAY <= 0.8)

        self.assertEqual(game.best_move(empty_board(), WHITE), (None, None, 0, 0))
        full = [[1 if (r + c) % 2 == 0 else 2 for c in range(SIZE)] for r in range(SIZE)]
        self.assertEqual(game.best_move(full, WHITE), (None, None, 0, 0))
        self.assertEqual(game.best_move(self.data["board"], 9), (None, None, 0, 0))

        boards = []
        for seed in range(30):
            if len(boards) >= 4:
                break
            rng = random.Random(seed + 555)
            data = self.random_position(rng, rng.randint(14, 34))
            if data["next"] == "ai" and game.legal_moves(data["board"], WHITE):
                boards.append(data["board"])
        self.assertGreaterEqual(len(boards), 3, "没有找到足够的白方中局样本")

        total = 0.0
        for board in boards:
            snapshot = copy.deepcopy(board)
            legal = game.legal_moves(board, WHITE)
            started = time.perf_counter()
            row, col, score, nodes = game.best_move(board)
            elapsed = time.perf_counter() - started
            total += elapsed
            self.assertEqual(board, snapshot, "best_move 不得修改棋盘")
            self.assertIn((row, col), legal, "AI 必须只下合法着法")
            self.assertIsInstance(score, int)
            self.assertIsInstance(nodes, int)
            self.assertGreaterEqual(nodes, 1)
            self.assertLessEqual(nodes, game.NODE_LIMIT)
            self.assertLess(elapsed, 1.0, "AI 单步耗时过长")
            again = game.best_move(board)
            self.assertEqual(again[:2], (row, col), "同一局面应得到相同的落点")
            self.assertEqual(again[2:], (score, nodes), "搜索应可复现")
            self.assertEqual(board, snapshot)
        self.assertLess(total, 5.0)

        tight = boards[0]
        legal = game.legal_moves(tight, WHITE)
        for budget in (1, 7, 40, 250):
            with self.subTest(node_limit=budget):
                row, col, _score, nodes = game.best_move(tight, node_limit=budget)
                self.assertIn((row, col), legal)
                self.assertLessEqual(nodes, budget, "节点预算必须硬性封顶")
        row, col, _score, nodes = game.best_move(tight, max_depth=0)
        self.assertIn((row, col), legal)
        self.assertEqual(nodes, 0)
        row, col, _score, nodes = game.best_move(tight, time_limit=0.000001)
        self.assertIn((row, col), legal)
        self.assertLessEqual(nodes, game.NODE_LIMIT)

    def test_ai_delay_only_schedules_white_turns_during_play(self):
        game = self.game
        self.assertEqual(game.ai_delay({"next": "ai", "status": "playing"}), game.AI_DELAY)
        self.assertIsNone(game.ai_delay({"next": "human", "status": "playing"}))
        for status in ("user_won", "bot_won", "draw", "stopped"):
            self.assertIsNone(game.ai_delay({"next": "ai", "status": status}), status)
            self.assertIsNone(game.ai_delay({"next": "human", "status": status}), status)
        self.assertIsNone(game.ai_delay({}))
        # Real states follow the same rule.
        self.assertIsNone(game.ai_delay(self.data))
        data = game.start({}, random.Random(1))
        game.advance(data, json.dumps({"row": 2, "col": 3}), random.Random(1))
        self.assertEqual(game.ai_delay(data), game.AI_DELAY)
        data["status"] = "stopped"
        self.assertIsNone(game.ai_delay(data))


class ReversiBridgeTests(ReversiBase):
    def test_describe_action(self):
        game, data = self.game, self.data
        text = game.describe_action(data, '{"row": 2, "col": 3}')
        self.assertIn("第 3 行第 4 列", text)
        self.assertIn("翻转了 1 枚白子", text)
        self.assertIn("第 4 行第 4 列", game.describe_action(data, '{"move": [3, 3]}'))
        for payload in ("", "not json", "{}", '{"row": 9, "col": 9}', '{"row": true, "col": 3}',
                        "[]", None, "3"):
            message = game.describe_action(data, payload)
            self.assertIsInstance(message, str)
            self.assertTrue(message)
        self.assertIn("已经有棋子", game.describe_action(data, '{"row": 3, "col": 3}'))
        self.assertIn("已经有棋子", game.describe_action(data, '{"move": [4, 4]}'))
        self.assertIn("不能落子", game.describe_action(data, '{"row": 0, "col": 0}'))
        self.assertIn("不能落子", game.describe_action(data, '{"row": 2, "col": 2}'))
        self.assertIn("第 1 行第 1 列", game.describe_action(data, '{"row": 0, "col": 0}'))
        # A valid coordinate still describes the intent even with odd data.
        self.assertIn("第 3 行第 4 列", game.describe_action({}, '{"row": 2, "col": 3}'))
        self.assertIsInstance(game.describe_action({}, "not json"), str)
        game.advance(data, '{"row": 2, "col": 3}', random.Random(1))
        self.assertIn("已经有棋子", game.describe_action(data, '{"row": 2, "col": 3}'))

    async def test_scene_details_gives_committed_facts_and_tolerates_odd_input(self):
        game, data = self.game, self.data
        for empty in (None, {}, [], "", "not a view", 0):
            self.assertIsNone(game.scene_details(empty))

        game.advance(data, '{"row": 2, "col": 3}', random.Random(1))
        await game.ai_turn(data, random.Random(1), no_model)
        view = game.public(data)
        snapshot = copy.deepcopy(view)
        scene = game.scene_details(view)
        self.assertEqual(view, snapshot)
        self.assertEqual(set(scene) >= {"summary", "move_count", "next", "status",
                                        "recent_moves", "disc_counts"}, True)
        self.assertEqual(scene["move_count"], 2)
        self.assertEqual(scene["next"], "human")
        self.assertEqual(scene["status"], "playing")
        self.assertEqual(scene["disc_counts"], view["disc_counts"])
        self.assertEqual(len(scene["recent_moves"]), 2)
        self.assertEqual([move["actor"] for move in scene["recent_moves"]], ["human", "ai"])
        self.assertEqual(scene["recent_moves"][0]["piece"], "黑子")
        self.assertEqual(scene["recent_moves"][1]["piece"], "白子")
        self.assertIn("第 3 行第 4 列", scene["recent_moves"][0]["label"])
        self.assertEqual(scene["recent_moves"][0]["flipped"], 1)
        self.assertEqual(scene["last_move"]["actor"], "ai")
        self.assertEqual(scene["last_move"]["piece"], "白子")
        self.assertIn("黑白棋", scene["summary"])
        self.assertIn("2 手", scene["summary"])
        self.assertIn("轮到用户落子", scene["summary"])
        self.assertIn("最近一手：白子", scene["summary"])
        serialized = json.dumps(scene, ensure_ascii=False)
        for leaked in ("nodes", "score", "bitboards", "search"):
            self.assertNotIn(leaked, serialized)

        # Terminal summaries carry disc counts and the result.
        user_data = self.configured(reopen_corner(USER_WIN_FINAL), "human")
        game.advance(user_data, '{"row": 0, "col": 0}', random.Random(1))
        scene = game.scene_details(game.public(user_data))
        self.assertEqual(scene["status"], "user_won")
        self.assertIn("用户", scene["summary"])
        self.assertIn("赢下这局", scene["summary"])
        self.assertIn("37 比 27", scene["summary"])
        self.assertEqual(scene["recent_moves"][-1]["flipped"], 1)
        draw_data = self.configured(reopen_corner(DRAW_FINAL), "human")
        game.advance(draw_data, '{"row": 0, "col": 0}', random.Random(1))
        scene = game.scene_details(game.public(draw_data))
        self.assertEqual(scene["status"], "draw")
        self.assertIn("和棋", scene["summary"])
        self.assertIn("32 枚", scene["summary"])
        bot_data = self.configured(reopen_white_corner(BOT_WIN_FINAL), "ai")
        await game.ai_turn(bot_data, random.Random(1), no_model)
        scene = game.scene_details(game.public(bot_data))
        self.assertEqual(scene["status"], "bot_won")
        self.assertIn("AI伙伴", scene["summary"])
        self.assertIn("40 比 24", scene["summary"])
        stopped = self.game.start({}, random.Random(1))
        self.game.concede(stopped)
        scene = game.scene_details(game.public(stopped))
        self.assertEqual(scene["status"], "stopped")
        self.assertIn("结束", scene["summary"])

        # Missing or odd fields never raise; at most six recent moves are kept.
        minimal = {"move_count": 9, "next": "ai", "status": "playing", "recent_moves": [
            {"col": "bad"},
            {"actor": "human", "row": 0, "col": 0},
            {"actor": "ai", "row": 0, "col": 1},
            {"actor": "human", "row": 0, "col": 2},
            {"actor": "ai", "row": 0, "col": 3},
            {"actor": "human", "row": 0, "col": 4},
            {"actor": "ai", "row": 0, "col": 5},
            {"actor": "human", "row": 0, "col": 6},
            {"actor": "ai", "row": 0, "col": 7},
        ]}
        scene = game.scene_details(minimal)
        self.assertEqual(len(scene["recent_moves"]), 6)
        self.assertIn("轮到AI伙伴落子", scene["summary"])
        self.assertIn("AI伙伴", scene["summary"])
        self.assertEqual(scene["disc_counts"], {"black": 0, "white": 0})
        scene = game.scene_details({"recent_moves": [{"actor": "ai", "row": 99, "col": 0}]})
        self.assertEqual(scene["recent_moves"], [])
        self.assertNotIn("last_move", scene)
        self.assertIn("黑白棋", scene["summary"])
        scene = game.scene_details({"status": "weird", "move_count": -3, "next": "??"})
        self.assertEqual(scene["status"], "playing")
        self.assertEqual(scene["move_count"], 0)
        self.assertEqual(scene["next"], "human")
        scene = game.scene_details({"disc_counts": {"black": 10, "white": 7},
                                    "move_count": 20, "next": "human", "status": "playing"})
        self.assertEqual(scene["disc_counts"], {"black": 10, "white": 7})
        self.assertIn("10 枚", scene["summary"])
        self.assertIn("7 枚", scene["summary"])
        scene = game.scene_details({"board": [[1, 2], ["bad"]], "status": "playing"})
        self.assertEqual(scene["disc_counts"], {"black": 1, "white": 1})
        json.dumps(scene, ensure_ascii=False)

    def test_hint_suggests_legal_move_and_never_mutates(self):
        game, data = self.game, self.data
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        move = hint_move(turn.facts)
        self.assertIn(move, OPENING_BLACK_MOVES)
        self.assertEqual(data, before)
        self.assertIn("行", turn.facts)
        self.assertIn("列", turn.facts)

        # After a human move it is AI's turn: hint only explains the wait.
        game.advance(data, '{"row": 2, "col": 3}', random.Random(1))
        thinking = copy.deepcopy(data)
        waiting = game.hint(data)
        self.assertTrue(waiting.generated)
        self.assertTrue(waiting.facts)
        self.assertEqual(data, thinking)
        self.assertIn("等我把这一手落好", waiting.facts)

        # A corner is available in this position, so the hint should point at it.
        corner = self.configured(swap_colors(CORNER_BOARD), "human")
        self.assertIn((7, 0), game.legal_moves(corner["board"], HUMAN))
        before_corner = copy.deepcopy(corner)
        message = game.hint(corner)
        self.assertEqual(corner, before_corner)
        self.assertEqual(hint_move(message.facts), (7, 0))
        self.assertIn("角位", message.facts)

        # On the opening board the suggested move must be legal and reversible.
        for seed in range(4):
            rng = random.Random(seed + 77)
            sample = self.random_position(rng, rng.randint(6, 40))
            if sample["next"] != "human" or not game.legal_moves(sample["board"], HUMAN):
                continue
            turn = game.hint(sample)
            self.assertIn(hint_move(turn.facts), game.legal_moves(sample["board"], HUMAN))
            self.assertTrue(turn.generated)

        stopped = self.game.start({}, random.Random(1))
        self.game.concede(stopped)
        before_stopped = copy.deepcopy(stopped)
        stopped_hint = game.hint(stopped)
        self.assertTrue(stopped_hint.generated)
        self.assertTrue(stopped_hint.facts)
        self.assertEqual(stopped, before_stopped)

        terminal = self.configured(AI_TERMINAL_BOARD, "ai")
        turn = game.hint(terminal)
        self.assertTrue(turn.generated)
        self.assertEqual(terminal, self.configured(AI_TERMINAL_BOARD, "ai"))

    async def test_concede_ends_game_compatibly(self):
        game, data = self.game, self.data
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["next"], "human")
        self.assertIn("收在这里", turn.facts)
        self.assertIn("棋盘还没落子", turn.facts)
        self.assertEqual(game.public(data)["status"], "stopped")
        self.assertEqual(game.public(data)["legal_moves"], [])
        self.assertIsNone(game.ai_delay(data))
        frozen = copy.deepcopy(data)
        later = game.advance(data, '{"row": 2, "col": 3}', random.Random(1))
        self.assertTrue(later.generated)
        self.assertEqual(data, frozen)

        # Mid-game, including while the AI would otherwise be due to move.
        data = self.game.start({}, random.Random(5))
        game.advance(data, '{"row": 2, "col": 3}', random.Random(1))
        self.assertEqual(game.ai_delay(data), game.AI_DELAY)
        frozen = copy.deepcopy(data)
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertIn("1 手", turn.facts)
        self.assertIn("收在这里", turn.facts)
        self.assertEqual(game.public(data)["move_count"], 1)
        self.assertEqual(game.public(data)["status"], "stopped")
        self.assertEqual(game.public(data)["legal_moves"], [])
        self.assertIsNone(game.ai_delay(data))
        frozen_after = copy.deepcopy(data)
        await game.ai_turn(data, random.Random(1), no_model)
        self.assertEqual(data, frozen_after)
        self.assertEqual(game.restart({}, random.Random(1), game.public(data))["status"], "playing")
        self.assertEqual(game.hint(data).generated, True)
        self.assertIn("未分胜负", game.scene_details(game.public(data))["summary"])


if __name__ == "__main__":
    unittest.main()
