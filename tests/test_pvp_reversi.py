"""PvP (two-seat) Reversi: both sides, automatic passes, forfeits, projection.

Seat 0 is black / first and maps to the game's existing ``human`` side; seat 1
is white / second and maps to the existing ``ai`` side.  No local AI is used in
PvP.  All solo behaviour is covered by ``tests/test_reversi.py`` and must stay
untouched.
"""

import copy
import json
import random
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_play_together.reversi import (  # noqa: E402
    AI,
    BLACK,
    CORNER_CELLS,
    HUMAN,
    WHITE,
    ReversiGame,
    SIZE,
)
from tests.test_reversi import (  # noqa: E402
    ADVANCE_AUTOPASS_BOARD,
    ADVANCE_TERMINAL_BOARD,
    AI_NO_MOVE_BOARD,
    AI_TERMINAL_BOARD,
    BOT_WIN_FINAL,
    CORNER_BOARD,
    DRAW_FINAL,
    GIFT_BOARD,
    OPENING_BLACK_MOVES,
    OPENING_WHITE_MOVES,
    PUBLIC_KEYS,
    USER_WIN_FINAL,
    ReversiBase,
    disc_counts,
    expected_status,
    hint_move,
    no_model,
    reopen_corner,
    reopen_white_corner,
    swap_colors,
)

PVP_PUBLIC_KEYS = PUBLIC_KEYS | {"pvp", "seat_names"}
BLACK_NAME = "阿黑"
WHITE_NAME = "小白"
NAMES = (BLACK_NAME, WHITE_NAME)


class ReversiPvpBase(ReversiBase):
    """Shared helpers for PvP states (the standard board helpers stay solo)."""

    def pvp_start(self, names=NAMES):
        data = self.game.start({}, random.Random(1))
        data["pvp"] = True
        data["seat_names"] = list(names)
        return data

    def pvp_configured(self, board, next_turn="human", names=NAMES):
        data = self.configured(board, next_turn)
        data["pvp"] = True
        data["seat_names"] = list(names)
        return data

    def payload(self, row, col):
        return json.dumps({"row": row, "col": col})


class ReversiPvpContractTests(ReversiPvpBase):
    def test_pvp_start_opening_instructions_and_public_flags(self):
        game, data = self.game, self.pvp_start()
        self.assertIs(data["pvp"], True)
        self.assertEqual(data["seat_names"], list(NAMES))
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["status"], "playing")

        opening = game.opening(data)
        self.assertFalse(opening.finished)
        for phrase in ("双人", BLACK_NAME, WHITE_NAME, "黑子", "先手", "白子", "后手", "8×8", "跳过", "和棋"):
            self.assertIn(phrase, opening.facts)
        for solo_phrase in ("伙伴", "我执白", "你执黑", "AI"):
            self.assertNotIn(solo_phrase, opening.facts)

        instructions = game.instructions(data)
        for phrase in (BLACK_NAME, WHITE_NAME, "黑子", "白子", "夹住", "翻转", "跳过", "角位", "和棋"):
            self.assertIn(phrase, instructions)
        for solo_phrase in ("伙伴", "你执黑", "AI"):
            self.assertNotIn(solo_phrase, instructions)

        view = game.public(data)
        self.assertEqual(set(view), PVP_PUBLIC_KEYS)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], list(NAMES))
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["move_count"], 0)
        self.assertEqual(view["disc_counts"], {"black": 2, "white": 2})
        self.assertEqual(view["legal_moves"], [{"row": r, "col": c} for r, c in OPENING_BLACK_MOVES])
        self.assertNotEqual(view["legal_moves"], [{"row": r, "col": c} for r, c in OPENING_WHITE_MOVES])
        self.assertEqual(view["rules"], instructions)
        self.assertIn("黑子", view["coordinates"])
        self.assertIn("白子", view["coordinates"])
        self.assertNotIn("伙伴", view["coordinates"])
        self.assertEqual(game.public(data, viewer="ai"), view)
        json.dumps(view, ensure_ascii=False)

        # The public projection is a deep copy, including the seat list.
        snapshot = copy.deepcopy(data)
        view["board"][0][0] = 99
        view["legal_moves"].append({"row": 0, "col": 0})
        view["disc_counts"]["black"] = 99
        view["seat_names"].append("篡改")
        view["rules"] = "changed"
        self.assertEqual(data, snapshot)

    def test_pvp_both_sides_place_flip_and_toggle(self):
        game, data = self.game, self.pvp_start()
        self.assertEqual(game.ai_delay(data), None)

        # --- seat 0 (black, "human" side) opens at (2, 3), flipping (3, 3).
        turn = game.advance(data, self.payload(2, 3), random.Random(1))
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "")
        self.assertIn(f"{BLACK_NAME}在第 3 行第 4 列落子", turn.facts)
        self.assertIn("翻转了 1 枚白子", turn.facts)
        self.assertIn(f"轮到{WHITE_NAME}落子", turn.facts)
        self.assertNotIn("伙伴", turn.facts)
        self.assertNotIn("我", turn.facts)
        self.assertEqual(data["board"][2][3], BLACK)
        self.assertEqual(data["board"][3][3], BLACK)
        self.assertEqual(data["board"][3][4], BLACK)
        self.assertEqual(data["board"][4][3], BLACK)
        self.assertEqual(data["board"][4][4], WHITE)
        self.assertEqual(game.disc_counts(data["board"]), {"black": 4, "white": 1})
        self.assertEqual(data["next"], "ai")
        self.assertIsNone(data.get("last_pass"))
        self.assertEqual(data["moves"][-1], {
            "player": 1, "row": 2, "col": 3, "flipped": [{"row": 3, "col": 3}],
        })
        self.assertIs(game.ai_delay(data), None)  # white's turn but no AI delay in PvP
        self.assertIs(game.ai_delay({**data, "status": "playing"}), None)

        view = game.public(data)
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["move_count"], 1)
        self.assertEqual(view["last_move"], {
            "player": 1, "row": 2, "col": 3, "flipped": [{"row": 3, "col": 3}],
        })
        white_moves = game.legal_moves(data["board"], WHITE)
        self.assertEqual(white_moves, [(2, 2), (2, 4), (4, 2)])
        self.assertEqual(view["legal_moves"], [{"row": r, "col": c} for r, c in white_moves])
        self.assertEqual(view["rules"], game.instructions(data))

        # --- seat 1 (white, "ai" side) replies at (2, 4), flipping (3, 4).
        before_board = copy.deepcopy(data["board"])
        expected_flips = game.flips_for(before_board, 2, 4, WHITE)
        self.assertEqual(expected_flips, [(3, 4)])
        turn = game.advance(data, self.payload(2, 4), random.Random(1))
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn(f"{WHITE_NAME}在第 3 行第 5 列落子", turn.facts)
        self.assertIn(f"翻转了 {len(expected_flips)} 枚黑子", turn.facts)
        self.assertIn(f"轮到{BLACK_NAME}落子", turn.facts)
        self.assertNotIn("伙伴", turn.facts)
        self.assertNotIn("我", turn.facts)
        self.assertEqual(data["board"][2][4], WHITE)
        self.assertEqual(data["board"][3][4], WHITE)
        for row, col in expected_flips:
            self.assertEqual(before_board[row][col], BLACK)
            self.assertEqual(data["board"][row][col], WHITE)
        self.assertEqual(game.disc_counts(data["board"]), {"black": 3, "white": 3})
        self.assertEqual(data["next"], "human")
        self.assertIsNone(data.get("last_pass"))
        self.assertEqual(data["moves"][-1]["player"], 2)
        self.assertEqual(data["moves"][-1]["flipped"], [{"row": 3, "col": 4}])
        self.assertIsNone(game.ai_delay(data))
        self.assertIs(data["pvp"], True)
        self.assertEqual(data["seat_names"], list(NAMES))

        view = game.public(data)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["move_count"], 2)
        self.assertEqual(view["last_move"]["player"], 2)
        self.assertEqual(view["last_move"]["row"], 2)
        self.assertEqual(view["last_move"]["col"], 4)
        self.assertEqual(view["legal_moves"],
                         [{"row": r, "col": c} for r, c in game.legal_moves(data["board"], BLACK)])
        self.assertEqual([move["actor"] for move in view["recent_moves"]], ["human", "ai"])
        self.assertEqual(view["recent_moves"][1]["piece"], "白子")

        # --- black moves again: the turn toggles back to white.
        black_moves = game.legal_moves(data["board"], BLACK)
        row, col = black_moves[0]
        turn = game.advance(data, self.payload(row, col), random.Random(1))
        self.assertEqual(data["moves"][-1]["player"], 1)
        if not turn.finished:
            self.assertEqual(data["next"], "ai")
            self.assertIsNone(game.ai_delay(data))
            self.assertIn(f"轮到{WHITE_NAME}落子", turn.facts)

    def test_pvp_rejects_wrong_side_and_illegal_payloads_without_mutation(self):
        game, data = self.game, self.pvp_start()

        # It is black's turn: a white-only opening square and junk payloads are
        # all refused without changing a single byte of state.
        self.assertIn((2, 4), OPENING_WHITE_MOVES)
        self.assertEqual(game.flips_for(data["board"], 2, 4, BLACK), [])
        rejected = [
            self.payload(2, 4), self.payload(3, 3), self.payload(0, 0), self.payload(2, 2),
            self.payload(-1, 2), self.payload(8, 2), "", "not json", "{}", "[]",
            '{"row": "2", "col": 3}', '{"row": 2, "col": 3, "player": 2}', None, 7,
        ]
        for payload in rejected:
            with self.subTest(side="human", payload=payload):
                before = copy.deepcopy(data)
                turn = game.advance(data, payload, random.Random(1))
                self.assertFalse(turn.finished)
                self.assertTrue(turn.generated)
                self.assertTrue(turn.facts)
                self.assertEqual(data, before)

        # Black plays a legal move; now white is to move.
        game.advance(data, self.payload(2, 3), random.Random(1))
        self.assertEqual(data["next"], "ai")
        white_legal = game.legal_moves(data["board"], WHITE)
        black_legal = game.legal_moves(data["board"], BLACK)
        black_only = [move for move in black_legal if move not in white_legal]
        self.assertTrue(black_only, "测试局面应存在只有黑方才能落子的点")
        row, col = black_only[0]
        # White to move: a black-only square, an occupied square and junk are
        # rejected untouched (this is the game-layer "wrong side" rejection).
        for payload in (self.payload(row, col), self.payload(2, 3), self.payload(0, 0),
                        "", "{}", '{"row": 2, "col": 3, "extra": 1}'):
            with self.subTest(side="ai", payload=payload):
                before = copy.deepcopy(data)
                turn = game.advance(data, payload, random.Random(1))
                self.assertFalse(turn.finished)
                self.assertTrue(turn.generated)
                self.assertTrue(turn.facts)
                self.assertEqual(data, before)
                self.assertNotIn("伙伴", turn.facts)
                self.assertNotIn("我", turn.facts)
        # The right side's legal move still works afterwards.
        turn = game.advance(data, self.payload(2, 2), random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["moves"][-1]["player"], 2)
        self.assertEqual(data["next"], "human")

        # Finished games refuse all further moves without mutation.
        terminal = self.pvp_configured(ADVANCE_TERMINAL_BOARD, "human")
        final = game.advance(terminal, self.payload(7, 7), random.Random(1))
        self.assertTrue(final.finished)
        self.assertEqual(final.outcome, "bot_won")
        frozen = copy.deepcopy(terminal)
        for payload in (self.payload(7, 7), self.payload(0, 0), "", None):
            later = game.advance(terminal, payload, random.Random(1))
            self.assertFalse(later.finished)
            self.assertTrue(later.generated)
            self.assertEqual(terminal, frozen)
        self.assertEqual(game.public(terminal)["legal_moves"], [])
        self.assertIsNone(game.ai_delay(terminal))

    def test_pvp_auto_passes_white_then_black_and_scores_user_win(self):
        game = self.game
        data = self.pvp_configured(ADVANCE_AUTOPASS_BOARD, "human")
        self.assertEqual(game.legal_moves(data["board"], BLACK), [(0, 7), (4, 7)])
        before_board = copy.deepcopy(data["board"])
        moves_before = len(data["moves"])

        # Black plays (0, 7): white has no legal placement, black still has
        # (4, 7).  White's turn must be skipped inside this same call.
        turn = game.advance(data, self.payload(0, 7), random.Random(1))
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "")
        self.assertIn("翻转了 4 枚白子", turn.facts)
        self.assertEqual(game.flips_for(before_board, 0, 7, BLACK), [
            (0, 6), (0, 5), (1, 6), (2, 5),
        ])
        self.assertEqual(turn.facts,
                         f"{BLACK_NAME}在第 1 行第 8 列落子，翻转了 4 枚白子。{BLACK_NAME}占住角位。"
                         f"{WHITE_NAME}没有合法落点，自动跳过这一手，轮到{BLACK_NAME}继续落子。")
        self.assertNotIn("伙伴", turn.facts)
        self.assertNotIn("我", turn.facts)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["last_pass"], "ai")
        self.assertEqual(game.legal_moves(data["board"], WHITE), [])
        self.assertEqual(game.legal_moves(data["board"], BLACK), [(4, 7)])
        self.assertEqual(game.disc_counts(data["board"]), {"black": 33, "white": 30})
        self.assertEqual(len(data["moves"]), moves_before + 1)
        self.assertEqual(data["moves"][-1]["player"], 1)
        self.assertIsNone(game.ai_delay(data))

        view = game.public(data)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["last_pass"], "ai")
        self.assertEqual(view["legal_moves"], [{"row": 4, "col": 7}])
        self.assertEqual(view["last_move"]["player"], 1)
        self.assertEqual(view["last_move"]["flipped"], [
            {"row": 0, "col": 6}, {"row": 0, "col": 5}, {"row": 1, "col": 6}, {"row": 2, "col": 5},
        ])

        # Black's only remaining move fills the board: 39:25, seat 0 wins.
        turn = game.advance(data, self.payload(4, 7), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("终局盘点", turn.facts)
        self.assertIn(f"{BLACK_NAME} 以 39 比 25 赢下这局", turn.facts)
        self.assertNotIn("伙伴", turn.facts)
        self.assertNotIn("你以", turn.facts)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(game.disc_counts(data["board"]), {"black": 39, "white": 25})
        self.assertEqual(game.public(data)["status"], "user_won")
        self.assertEqual(game.public(data)["legal_moves"], [])
        self.assertIsNone(game.public(data)["last_pass"])
        self.assertIsNone(game.ai_delay(data))
        self.assertEqual([move["player"] for move in data["moves"][-2:]], [1, 1])
        self.assertIs(data["pvp"], True)
        self.assertEqual(data["seat_names"], list(NAMES))

    def test_pvp_auto_passes_black_then_white_and_scores_bot_win(self):
        game = self.game
        # Colour-swapped board: now seat 1 (white) moves first, and after
        # white's (0, 7) black has no legal placement while white still does.
        data = self.pvp_configured(swap_colors(ADVANCE_AUTOPASS_BOARD), "ai")
        self.assertEqual(game.legal_moves(data["board"], WHITE), [(0, 7), (4, 7)])
        self.assertTrue(game.legal_moves(data["board"], BLACK))
        before_board = copy.deepcopy(data["board"])
        moves_before = len(data["moves"])

        turn = game.advance(data, self.payload(0, 7), random.Random(1))
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "")
        self.assertIn("翻转了 4 枚黑子", turn.facts)
        self.assertEqual(game.flips_for(before_board, 0, 7, WHITE), [
            (0, 6), (0, 5), (1, 6), (2, 5),
        ])
        self.assertEqual(turn.facts,
                         f"{WHITE_NAME}在第 1 行第 8 列落子，翻转了 4 枚黑子。{WHITE_NAME}占住角位。"
                         f"{BLACK_NAME}没有合法落点，自动跳过这一手，轮到{WHITE_NAME}继续落子。")
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["last_pass"], "human")
        self.assertEqual(game.legal_moves(data["board"], BLACK), [])
        self.assertEqual(game.legal_moves(data["board"], WHITE), [(4, 7)])
        self.assertEqual(game.disc_counts(data["board"]), {"black": 30, "white": 33})
        self.assertEqual(len(data["moves"]), moves_before + 1)
        self.assertEqual(data["moves"][-1]["player"], 2)
        self.assertIsNone(game.ai_delay(data))

        view = game.public(data)
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["last_pass"], "human")
        self.assertEqual(view["legal_moves"], [{"row": 4, "col": 7}])
        self.assertEqual(view["last_move"]["player"], 2)

        # White's last move fills the board: 39:25, seat 1 wins -> bot_won.
        turn = game.advance(data, self.payload(4, 7), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("终局盘点", turn.facts)
        self.assertIn(f"{WHITE_NAME} 以 39 比 25 赢下这局", turn.facts)
        self.assertNotIn("伙伴", turn.facts)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(game.disc_counts(data["board"]), {"black": 25, "white": 39})
        self.assertEqual(game.public(data)["status"], "bot_won")
        self.assertEqual(game.public(data)["legal_moves"], [])
        self.assertIsNone(game.ai_delay(data))
        self.assertEqual([move["player"] for move in data["moves"][-2:]], [2, 2])
        self.assertIs(data["pvp"], True)
        self.assertEqual(data["seat_names"], list(NAMES))

    def test_pvp_side_already_unable_to_move_passes_without_consuming_a_move(self):
        game = self.game
        # White has no legal placement at all; black's only move is (7, 7).
        data = self.pvp_configured(AI_NO_MOVE_BOARD, "ai")
        self.assertEqual(game.legal_moves(data["board"], WHITE), [])
        self.assertEqual(game.legal_moves(data["board"], BLACK), [(7, 7)])
        before = copy.deepcopy(data)
        # Any well-formed board coordinate reveals that white is stuck: the
        # engine passes white's turn instead of letting the table deadlock.
        turn = game.advance(data, self.payload(7, 7), random.Random(1))
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.facts,
                         f"{WHITE_NAME}没有合法落点，自动跳过这一手，轮到{BLACK_NAME}落子。")
        self.assertEqual(data["board"], before["board"])
        self.assertEqual(data["moves"], before["moves"])
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["last_pass"], "ai")
        self.assertEqual(game.public(data)["legal_moves"], [{"row": 7, "col": 7}])
        self.assertIsNone(game.ai_delay(data))

        # Junk syntax never mutates, even while a side is stuck.
        frozen = copy.deepcopy(data)
        junk = game.advance(data, "not a move", random.Random(1))
        self.assertTrue(junk.generated)
        self.assertEqual(data, frozen)

        # Black can now fill the last square; the game ends by disc count.
        turn = game.advance(data, self.payload(7, 7), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, expected_status(data["board"]))
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("终局盘点", turn.facts)
        self.assertIn(f"{BLACK_NAME} 以 41 比 23 赢下这局", turn.facts)
        self.assertEqual(game.disc_counts(data["board"]), {"black": 41, "white": 23})
        self.assertEqual(data["moves"][-1]["player"], 1)

        # A hand-built full board where neither side can move finishes by
        # disc count through the same pass path without appending any move.
        full = self.pvp_configured(DRAW_FINAL, "human")
        self.assertEqual(game.legal_moves(full["board"], BLACK), [])
        self.assertEqual(game.legal_moves(full["board"], WHITE), [])
        move_count = len(full["moves"])
        turn = game.advance(full, self.payload(0, 0), random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertEqual(full["status"], "draw")
        self.assertEqual(len(full["moves"]), move_count)
        self.assertIn("这局和棋", turn.facts)
        self.assertIn("终局盘点", turn.facts)
        self.assertEqual(game.public(full)["legal_moves"], [])
        self.assertIsNone(game.ai_delay(full))

    def test_pvp_full_games_never_stall_and_match_disc_counts(self):
        game = self.game
        finished_outcomes = []
        for seed in range(6):
            rng = random.Random(2024 + seed)
            data = self.pvp_start()
            last_player = None
            for _ in range(140):
                if data["status"] != "playing":
                    break
                side = data["next"]
                player = BLACK if side == "human" else WHITE
                legal = game.legal_moves(data["board"], player)
                self.assertTrue(legal, f"seed={seed}: 轮到 {side} 时不应无子可下")
                view = game.public(data)
                self.assertEqual(view["legal_moves"], [{"row": row, "col": col} for row, col in legal])
                before_board = copy.deepcopy(data["board"])
                row, col = rng.choice(legal)
                expected_flips = game.flips_for(before_board, row, col, player)
                moves_before = len(data["moves"])
                turn = game.advance(data, self.payload(row, col), rng)
                self.assertTrue(turn.generated)
                self.assertEqual(len(data["moves"]), moves_before + 1)
                logged = data["moves"][-1]
                self.assertEqual(logged["player"], player)
                self.assertEqual((logged["row"], logged["col"]), (row, col))
                self.assertEqual([(item["row"], item["col"]) for item in logged["flipped"]],
                                 expected_flips)
                self.assertEqual(data["board"][row][col], player)
                for flip_row, flip_col in expected_flips:
                    self.assertEqual(before_board[flip_row][flip_col], WHITE if player == BLACK else BLACK)
                    self.assertEqual(data["board"][flip_row][flip_col], player)
                self.assertEqual(sum(1 for line in data["board"] for value in line if value),
                                 len(data["moves"]) + 4)
                self.assertIsNone(game.ai_delay(data))
                if turn.finished:
                    self.assertEqual(data["status"], turn.outcome)
                    self.assertIn(turn.outcome, ("user_won", "bot_won", "draw"))
                    self.assertIn("终局盘点", turn.facts)
                    if turn.outcome == "user_won":
                        self.assertIn(f"{BLACK_NAME} 以", turn.facts)
                    elif turn.outcome == "bot_won":
                        self.assertIn(f"{WHITE_NAME} 以", turn.facts)
                    self.assertNotIn("伙伴", turn.facts)
                    self.assertEqual(game.public(data)["legal_moves"], [])
                    break
                other_player = WHITE if player == BLACK else BLACK
                other_legal = game.legal_moves(data["board"], other_player)
                own_legal = game.legal_moves(data["board"], player)
                if data["next"] == side:
                    # The opponent had no move: they were skipped for free and
                    # the mover keeps the turn with at least one legal option.
                    self.assertEqual(data["last_pass"], "ai" if side == "human" else "human")
                    self.assertEqual(other_legal, [])
                    self.assertTrue(own_legal)
                    self.assertIn("自动跳过", turn.facts)
                else:
                    self.assertEqual(data["next"], "ai" if side == "human" else "human")
                    self.assertIsNone(data.get("last_pass"))
                    self.assertTrue(other_legal)
                # Whoever is to move next always has a legal move: no deadlock.
                next_player = BLACK if data["next"] == "human" else WHITE
                self.assertTrue(game.legal_moves(data["board"], next_player))
                if data["last_pass"] == ("ai" if side == "human" else "human"):
                    self.assertEqual(data["next"], side)
                last_player = player
            else:
                self.fail(f"seed={seed}: PvP 对局在 140 步内仍未结束")
            self.assertEqual(data["status"], expected_status(data["board"]))
            self.assertIn(data["status"], ("user_won", "bot_won", "draw"))
            self.assertIs(data["pvp"], True)
            self.assertEqual(data["seat_names"], list(NAMES))
            self.assertEqual(game.legal_moves(data["board"], BLACK), [])
            self.assertEqual(game.legal_moves(data["board"], WHITE), [])
            self.assertEqual(game.public(data)["legal_moves"], [])
            self.assertIsNone(game.ai_delay(data))
            # Neither side may be stuck while the game is still playing.
            self.assertIn(last_player, (BLACK, WHITE))
            finished_outcomes.append(data["status"])
        self.assertGreaterEqual(len(finished_outcomes), 1)
        self.assertTrue(set(finished_outcomes) <= {"user_won", "bot_won", "draw"})

    def test_pvp_concede_both_sides_and_never_overwrites_a_result(self):
        game = self.game
        # --- seat 0 (black) is to move and concedes -> seat 1 wins (bot_won).
        data = self.pvp_start()
        before_board = copy.deepcopy(data["board"])
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "ai")
        self.assertIsNone(data.get("last_pass"))
        self.assertEqual(data["board"], before_board)
        self.assertEqual(data["moves"], [])
        self.assertEqual(turn.facts, f"{BLACK_NAME} 认输了，这局由 {WHITE_NAME} 拿下。")
        self.assertNotIn("伙伴", turn.facts)
        self.assertNotIn("你", turn.facts)
        self.assertEqual(game.public(data)["status"], "bot_won")
        self.assertEqual(game.public(data)["legal_moves"], [])
        self.assertIsNone(game.ai_delay(data))

        frozen = copy.deepcopy(data)
        again = game.concede(data)
        self.assertFalse(again.finished)
        self.assertTrue(again.generated)
        self.assertTrue(again.facts)
        self.assertEqual(data, frozen)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "ai")
        self.assertEqual(game.advance(data, self.payload(2, 3), random.Random(1)).outcome, "")
        self.assertEqual(data, frozen)

        # --- seat 1 (white) is to move and concedes -> seat 0 wins (user_won).
        data = self.pvp_start()
        game.advance(data, self.payload(2, 3), random.Random(1))
        self.assertEqual(data["next"], "ai")
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], "human")
        self.assertIsNone(data.get("last_pass"))
        self.assertEqual(turn.facts, f"{WHITE_NAME} 认输了，这局由 {BLACK_NAME} 拿下。")
        self.assertEqual(len(data["moves"]), 1)
        self.assertEqual(data["moves"][-1]["player"], 1)
        self.assertEqual(game.public(data)["status"], "user_won")
        self.assertEqual(game.public(data)["legal_moves"], [])
        self.assertIsNone(game.ai_delay(data))
        frozen = copy.deepcopy(data)
        self.assertFalse(game.concede(data).finished)
        self.assertEqual(data, frozen)

        # --- a naturally finished game is not rewritten by a later concede.
        terminal = self.pvp_configured(ADVANCE_TERMINAL_BOARD, "human")
        final = game.advance(terminal, self.payload(7, 7), random.Random(1))
        self.assertTrue(final.finished)
        self.assertEqual(final.outcome, "bot_won")
        frozen = copy.deepcopy(terminal)
        later = game.concede(terminal)
        self.assertFalse(later.finished)
        self.assertTrue(later.generated)
        self.assertEqual(terminal, frozen)
        self.assertEqual(terminal["status"], "bot_won")

        # --- conceding does not lose the PvP flags or seat names.
        self.assertIs(data["pvp"], True)
        self.assertEqual(data["seat_names"], list(NAMES))
        self.assertEqual(game.public(terminal)["status"], "bot_won")
        self.assertIs(data["pvp"], True)

    async def test_pvp_ai_delay_and_ai_turn_are_inert(self):
        game = self.game
        # ai_delay is always None in PvP, whatever the turn/status or shape.
        data = self.pvp_start()
        self.assertIsNone(game.ai_delay(data))
        game.advance(data, self.payload(2, 3), random.Random(1))
        self.assertEqual(data["next"], "ai")
        self.assertIsNone(game.ai_delay(data))
        for status in ("user_won", "bot_won", "draw", "stopped"):
            self.assertIsNone(game.ai_delay({**data, "status": status, "next": "ai"}), status)
            self.assertIsNone(game.ai_delay({"pvp": True, "next": "ai", "status": status}), status)
        self.assertIsNone(game.ai_delay({"pvp": True, "next": "ai", "status": "playing"}))
        self.assertIsNone(game.ai_delay({}))

        # ai_turn must never be needed; calling it is harmless and read-only.
        before = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), no_model)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "")
        self.assertTrue(turn.facts)
        self.assertIn("双人", turn.facts)
        self.assertNotIn("伙伴", turn.facts)
        self.assertEqual(data, before)

        # Finished PvP states are also left untouched.
        finished = self.pvp_configured(reopen_corner(USER_WIN_FINAL), "human")
        game.advance(finished, self.payload(0, 0), random.Random(1))
        self.assertEqual(finished["status"], "user_won")
        frozen = copy.deepcopy(finished)
        turn = await game.ai_turn(finished, random.Random(1), no_model)
        self.assertTrue(turn.generated)
        self.assertEqual(finished, frozen)

        # Solo and PvP hints share the read-only property; the AI never moves
        # after a PvP hint either.
        hint_data = self.pvp_start()
        game.advance(hint_data, self.payload(2, 3), random.Random(1))
        frozen = copy.deepcopy(hint_data)
        hint = game.hint(hint_data)
        self.assertTrue(hint.generated)
        self.assertEqual(hint_data, frozen)
        self.assertEqual(hint_data["next"], "ai")
        self.assertIsNone(game.ai_delay(hint_data))
        turn = await game.ai_turn(hint_data, random.Random(1), no_model)
        self.assertEqual(hint_data, frozen)

    def test_pvp_hint_is_legal_for_both_sides_and_read_only(self):
        game = self.game

        # Opening: black (seat 0) to move.
        data = self.pvp_start()
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(data, before)
        self.assertIn(f"提示：{BLACK_NAME}", turn.facts)
        self.assertIn("可以看看", turn.facts)
        self.assertIn(hint_move(turn.facts), OPENING_BLACK_MOVES)
        self.assertNotIn("伙伴", turn.facts)
        self.assertNotIn("我", turn.facts)
        self.assertNotIn("你", turn.facts)

        # After black's move: white (seat 1) to move; hint must target a legal
        # white placement and still not change anything.
        game.advance(data, self.payload(2, 3), random.Random(1))
        self.assertEqual(data["next"], "ai")
        white_legal = game.legal_moves(data["board"], WHITE)
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertTrue(turn.generated)
        self.assertEqual(data, before)
        self.assertIn(f"提示：{WHITE_NAME}", turn.facts)
        self.assertIn("枚黑子", turn.facts)
        self.assertIn(hint_move(turn.facts), white_legal)
        self.assertNotIn("伙伴", turn.facts)
        self.assertNotIn("我", turn.facts)
        self.assertNotIn("你", turn.facts)

        # Corner awareness works for either side.
        black_corner = self.pvp_configured(swap_colors(CORNER_BOARD), "human")
        self.assertIn((7, 0), game.legal_moves(black_corner["board"], BLACK))
        before = copy.deepcopy(black_corner)
        turn = game.hint(black_corner)
        self.assertEqual(black_corner, before)
        self.assertEqual(hint_move(turn.facts), (7, 0))
        self.assertIn("角位", turn.facts)
        self.assertIn(f"提示：{BLACK_NAME}", turn.facts)

        white_corner = self.pvp_configured(CORNER_BOARD, "ai")
        self.assertIn((7, 0), game.legal_moves(white_corner["board"], WHITE))
        before = copy.deepcopy(white_corner)
        turn = game.hint(white_corner)
        self.assertEqual(white_corner, before)
        self.assertEqual(hint_move(turn.facts), (7, 0))
        self.assertIn("角位", turn.facts)
        self.assertIn(f"提示：{WHITE_NAME}", turn.facts)
        self.assertNotIn("伙伴", turn.facts)

        # A stuck side gets a friendly explanation rather than a crash.
        stuck = self.pvp_configured(AI_NO_MOVE_BOARD, "ai")
        before = copy.deepcopy(stuck)
        turn = game.hint(stuck)
        self.assertTrue(turn.generated)
        self.assertIn(WHITE_NAME, turn.facts)
        self.assertEqual(stuck, before)

        # Finished states stay inert.
        finished = self.pvp_configured(reopen_corner(USER_WIN_FINAL), "human")
        game.advance(finished, self.payload(0, 0), random.Random(1))
        self.assertEqual(finished["status"], "user_won")
        frozen = copy.deepcopy(finished)
        turn = game.hint(finished)
        self.assertTrue(turn.generated)
        self.assertTrue(turn.facts)
        self.assertEqual(finished, frozen)
        stopped = self.pvp_start()
        game.concede(stopped)
        frozen = copy.deepcopy(stopped)
        turn = game.hint(stopped)
        self.assertTrue(turn.generated)
        self.assertEqual(stopped, frozen)

        # Suggestions are legal on random PvP positions for either side and
        # never mutate the board.
        rng = random.Random(4242)
        data = self.pvp_start()
        for _ in range(18):
            if data["status"] != "playing":
                break
            side = data["next"]
            player = BLACK if side == "human" else WHITE
            legal = game.legal_moves(data["board"], player)
            if legal:
                before = copy.deepcopy(data)
                turn = game.hint(data)
                self.assertTrue(turn.generated)
                self.assertEqual(data, before)
                self.assertIn(hint_move(turn.facts), legal)
                name = BLACK_NAME if player == BLACK else WHITE_NAME
                self.assertIn(f"提示：{name}", turn.facts)
            move = rng.choice(game.legal_moves(data["board"], player))
            game.advance(data, self.payload(*move), rng)

    def test_pvp_describe_action_and_scene_details_are_neutral(self):
        game, data = self.game, self.pvp_start()
        text = game.describe_action(data, self.payload(2, 3))
        self.assertIn(f"{BLACK_NAME}在第 3 行第 4 列落子", text)
        self.assertIn("翻转了 1 枚白子", text)
        self.assertNotIn("伙伴", text)
        self.assertIn("已经有棋子", game.describe_action(data, self.payload(3, 3)))
        self.assertIn("不能落子", game.describe_action(data, self.payload(0, 0)))
        self.assertIn("第 1 行第 1 列", game.describe_action(data, self.payload(0, 0)))
        self.assertTrue(game.describe_action(data, "not a move"))

        game.advance(data, self.payload(2, 3), random.Random(1))
        self.assertEqual(data["next"], "ai")
        # White to move: description uses white's name and flips black stones.
        text = game.describe_action(data, self.payload(2, 4))
        self.assertIn(f"{WHITE_NAME}在第 3 行第 5 列落子", text)
        self.assertIn("翻转了 1 枚黑子", text)
        self.assertNotIn("伙伴", text)
        # A black-only square is not a legal placement for white.
        self.assertIn("不能落子", game.describe_action(data, self.payload(4, 5)))
        self.assertIn("已经有棋子", game.describe_action(data, self.payload(2, 3)))
        # A non-dict ``data`` still describes the coordinate intent safely.
        self.assertIn("第 3 行第 4 列", game.describe_action({}, self.payload(2, 3)))
        self.assertNotIn("伙伴", game.describe_action({}, self.payload(2, 3)))

        playing_view = game.public(data)
        scene = game.scene_details(playing_view)
        self.assertEqual(scene["status"], "playing")
        self.assertIn(f"轮到{WHITE_NAME}（白子）落子", scene["summary"])
        self.assertIn("黑子 4 枚", scene["summary"])
        self.assertNotIn("用户", scene["summary"])
        self.assertNotIn("AI伙伴", scene["summary"])
        self.assertEqual(scene["last_move"]["piece"], "黑子")
        self.assertEqual(scene["last_move"]["actor"], "human")
        snapshot = copy.deepcopy(playing_view)
        game.scene_details(playing_view)
        self.assertEqual(playing_view, snapshot)

        # Seat 0 win summary.
        user_data = self.pvp_configured(reopen_corner(USER_WIN_FINAL), "human")
        game.advance(user_data, self.payload(0, 0), random.Random(1))
        scene = game.scene_details(game.public(user_data))
        self.assertEqual(scene["status"], "user_won")
        self.assertIn(f"{BLACK_NAME}（黑子）以 37 比 27 赢下这局", scene["summary"])
        self.assertNotIn("用户", scene["summary"])
        self.assertNotIn("AI伙伴", scene["summary"])

        # Seat 1 win summary.
        bot_data = self.pvp_configured(reopen_white_corner(BOT_WIN_FINAL), "ai")
        game.advance(bot_data, self.payload(0, 0), random.Random(1))
        scene = game.scene_details(game.public(bot_data))
        self.assertEqual(scene["status"], "bot_won")
        self.assertIn(f"{WHITE_NAME}（白子）以 40 比 24 赢下这局", scene["summary"])
        self.assertNotIn("AI伙伴", scene["summary"])

        # Draw and stopped summaries are neutral too.
        draw_data = self.pvp_configured(reopen_corner(DRAW_FINAL), "human")
        game.advance(draw_data, self.payload(0, 0), random.Random(1))
        scene = game.scene_details(game.public(draw_data))
        self.assertIn("和棋", scene["summary"])
        self.assertNotIn("用户", scene["summary"])
        self.assertNotIn("AI伙伴", scene["summary"])
        stopped = self.pvp_start()
        game.concede(stopped)
        view = game.public(stopped)
        view["status"] = "stopped"  # a PvP view that ended via stop, not concede
        scene = game.scene_details(view)
        self.assertIn("未分胜负", scene["summary"])
        self.assertNotIn("用户", scene["summary"])
        self.assertNotIn("AI伙伴", scene["summary"])

    def test_pvp_public_is_allowlisted_and_flags_survive_restart(self):
        game, data = self.game, self.pvp_start()
        data["ai_debug"] = {"nodes": 4999, "search": "secret-minimax-tree", "rng": 12345}
        data["secret_seed"] = 987654
        data["last_pass_history"] = ["secret"]
        game.advance(data, self.payload(2, 3), random.Random(1))

        view = game.public(data)
        self.assertEqual(set(view), PVP_PUBLIC_KEYS)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], list(NAMES))
        serialized = json.dumps(view, ensure_ascii=False)
        for leaked in ("ai_debug", "secret_seed", "secret-minimax-tree", "nodes",
                       "4999", "987654", "search", "last_pass_history"):
            self.assertNotIn(leaked, serialized)
        for forbidden in ("moves", "bitboards", "score", "node_limit", "depth", "last_pass_history"):
            self.assertNotIn(forbidden, view)

        before = copy.deepcopy(data)
        view["board"][0][0] = 99
        view["legal_moves"].clear()
        view["seat_names"][0] = "篡改"
        view["pvp"] = False
        view["last_move"]["flipped"].clear()
        self.assertEqual(data, before)

        # A PvP rematch restarted from the previous public view keeps the two
        # seats and the PvP marker, on a fresh standard board.
        snapshot_view = copy.deepcopy(game.public(data))
        fresh = game.restart({}, random.Random(9), snapshot_view)
        self.assertIs(fresh["pvp"], True)
        self.assertEqual(fresh["seat_names"], list(NAMES))
        fresh_board = game.start({}, random.Random(10))["board"]
        self.assertEqual(fresh["board"], fresh_board)
        self.assertEqual(fresh["next"], "human")
        self.assertEqual(fresh["moves"], [])
        self.assertEqual(fresh["status"], "playing")
        self.assertIsNone(fresh.get("last_pass"))
        self.assertEqual(game.disc_counts(fresh["board"]), {"black": 2, "white": 2})
        frozen_view = copy.deepcopy(snapshot_view)
        self.assertEqual(game.public(fresh)["seat_names"], list(NAMES))
        self.assertEqual(snapshot_view, frozen_view)
        # The fresh state is independent of the previous view and private data.
        fresh["seat_names"].append("改动")
        fresh["board"][0][0] = 1
        self.assertEqual(snapshot_view["seat_names"], list(NAMES))
        self.assertEqual(snapshot_view["board"][0][0], 0)
        self.assertNotIn("ai_debug", fresh)
        self.assertNotIn("secret_seed", fresh)

        # Solo restart stays completely unchanged: no PvP keys appear.
        solo = game.start({}, random.Random(1))
        solo_view = game.public(solo)
        self.assertEqual(set(solo_view), PUBLIC_KEYS)
        self.assertNotIn("pvp", solo_view)
        self.assertNotIn("seat_names", solo_view)
        solo_fresh = game.restart({}, random.Random(3), solo_view)
        self.assertNotIn("pvp", solo_fresh)
        self.assertNotIn("seat_names", solo_fresh)
        self.assertEqual(set(game.public(solo_fresh)), PUBLIC_KEYS)

        # A view without PvP information (e.g. legacy) also restarts solo.
        legacy_fresh = game.restart({}, random.Random(4), {"status": "user_won"})
        self.assertNotIn("pvp", legacy_fresh)
        self.assertNotIn("seat_names", legacy_fresh)

    def test_pvp_seat_names_fall_back_safely_and_never_crash(self):
        game = self.game
        cases = [
            ({}, "玩家 1", "玩家 2"),
            ({"seat_names": []}, "玩家 1", "玩家 2"),
            ({"seat_names": ["阿黑"]}, "阿黑", "玩家 2"),
            ({"seat_names": ["  阿黑  ", "小白 "]}, "阿黑", "小白"),
            ({"seat_names": ["", "   "]}, "玩家 1", "玩家 2"),
            ({"seat_names": [123, None]}, "玩家 1", "玩家 2"),
            ({"seat_names": "阿黑"}, "玩家 1", "玩家 2"),
            ({"seat_names": ["阿黑", "小白", "多余"]}, "阿黑", "小白"),
        ]
        for extra, black_name, white_name in cases:
            with self.subTest(extra=extra):
                data = game.start({}, random.Random(1))
                data["pvp"] = True
                data.update(extra)
                opening = game.opening(data)
                self.assertIn(black_name, opening.facts)
                self.assertIn(white_name, opening.facts)
                view = game.public(data)
                self.assertEqual(view["seat_names"], [black_name, white_name])
                self.assertIs(view["pvp"], True)
                self.assertIsNone(game.ai_delay(data))
                hint = game.hint(data)
                self.assertTrue(hint.generated)
                self.assertIn(black_name, hint.facts)
                # A move still works and keeps the seat names present.
                turn = game.advance(data, self.payload(2, 3), random.Random(1))
                self.assertFalse(turn.finished)
                self.assertIn(black_name, turn.facts)
                if "seat_names" in extra:
                    self.assertEqual(data["seat_names"], extra["seat_names"])
                else:
                    self.assertNotIn("seat_names", data)
                self.assertEqual(game.public(data)["seat_names"], [black_name, white_name])
                concede = game.concede(data)
                self.assertTrue(concede.finished)
                self.assertIn(white_name, concede.facts)
                self.assertIs(data["pvp"], True)


if __name__ == "__main__":
    unittest.main()
