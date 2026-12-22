"""Tests for the English draughts (checkers) game: rules, AI, PvP and projections.

Run from the repository folder (with a writable TEMP/TMP):

    python -m unittest tests.test_checkers -v

The suite imports the rule module directly (plus ``framework.pvp_turn_state``
for the shared PvP turn contract); it never depends on the game registry, so
it works before or after the lead wires ``checkers`` into ``games.py``.
"""

from __future__ import annotations

import asyncio
import copy
import json
import random
import re
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_play_together import checkers as checkers_module  # noqa: E402
from astrbot_plugin_play_together.checkers import (  # noqa: E402
    AI,
    AI_DELAY,
    BLACK,
    BLACK_KING,
    BLACK_MAN,
    CHAIN_AI_DELAY,
    CHECKERS_KEYS,
    DRAW_HALF_MOVES,
    EMPTY,
    HUMAN,
    RECENT_LIMIT,
    RED,
    RED_KING,
    RED_MAN,
    SIZE,
    TERMINAL,
    CheckersGame,
    _choose_first_step,
    _gen_turns,
    _legal_steps,
    _sq_to_rc,
    _to_bits,
)
from astrbot_plugin_play_together.framework import pvp_turn_state  # noqa: E402
from astrbot_plugin_play_together.game_api import BOARD_GAMES, Game, Turn  # noqa: E402

NAMES = ("阿红", "阿黑")
PIECES = {"r": RED_MAN, "R": RED_KING, "b": BLACK_MAN, "B": BLACK_KING}

SOLO_PUBLIC_KEYS = {
    "game_name", "board", "next", "status", "outcome", "finished", "end_reason",
    "legal_moves", "chain", "last_move", "recent_moves", "move_count",
    "capture_count", "no_progress", "pieces", "sides", "rules", "coordinates",
}
PVP_PUBLIC_KEYS = SOLO_PUBLIC_KEYS | {"pvp", "seat_names"}
MOVE_KEYS = {"seat", "from", "to", "path", "captured", "promoted", "chain", "jumps"}
LEGAL_KEYS = {"from", "to", "capture", "captured", "promoted", "seat"}
CELL_RE = re.compile(r"第 \d+ 行第 \d+ 列")


def sparse(*cells):
    """Build a board from ``("r", row, col)`` cells; every cell must be dark."""
    board = [[EMPTY] * SIZE for _ in range(SIZE)]
    for code, row, col in cells:
        if (row + col) % 2 != 1:
            raise AssertionError(f"fixture cell {(row, col)} is not a playable dark square")
        board[row][col] = PIECES[code]
    return board


def coords(pairs):
    return [(tuple(pair[0]), tuple(pair[1])) for pair in pairs]


def room(phase="playing", outcome=""):
    return SimpleNamespace(phase=phase, outcome=outcome)


# ---------------------------------------------------------------------------
# Fixtures (all cells verified dark by ``sparse``)
# ---------------------------------------------------------------------------
# Red has a mandatory capture (5,2)x(4,3)->(3,4) and a tempting quiet move (7,0)->(6,1).
F_CAPTURE = sparse(("r", 5, 2), ("r", 7, 0), ("b", 4, 3), ("b", 0, 1))
# Red must capture *backwards*: (3,4)x(4,3)->(5,2).
F_BACK_CAPTURE = sparse(("r", 3, 4), ("r", 7, 0), ("b", 4, 3), ("b", 0, 1))
# Black (in PvP seat 1) must capture forwards: (2,3)x(3,4)->(4,5).
F_BLACK_FORWARD = sparse(("b", 2, 3), ("b", 0, 1), ("r", 3, 4), ("r", 7, 6))
# Black must capture backwards: (5,4)x(4,3)->(3,2).
F_BLACK_BACK = sparse(("b", 5, 4), ("b", 0, 1), ("r", 4, 3), ("r", 7, 6))
# Red double jump: (5,2)x(4,3)->(3,4)x(2,5)->(1,6).
F_DOUBLE = sparse(("r", 5, 2), ("r", 7, 0), ("b", 4, 3), ("b", 2, 5), ("b", 0, 1))
# Red triple jump: (7,2)x(6,3)->(5,4)x(4,5)->(3,6)x(2,5)->(1,4).
F_TRIPLE = sparse(("r", 7, 2), ("r", 7, 0), ("b", 6, 3), ("b", 4, 5), ("b", 2, 5), ("b", 0, 1))
# Red man jumps to the king row at (0,3); as a king it *could* jump (1,4)->(2,5), but must stop.
F_PROMO_JUMP = sparse(("r", 2, 1), ("b", 1, 2), ("b", 1, 4))
# Red double jump whose second hop crowns at (0,3); a fresh king could jump (1,2)->(2,1), but stops.
F_PROMO_CHAIN = sparse(("r", 4, 3), ("b", 3, 4), ("b", 1, 4), ("b", 1, 2))
# Quiet red promotion: (1,2)->(0,1) or (0,3).
F_QUIET_PROMO = sparse(("r", 1, 2), ("r", 7, 0), ("b", 0, 7))
# Black capture into promotion: (5,4)x(6,5)->(7,6).
F_BLACK_PROMO_CAPTURE = sparse(("b", 5, 4), ("r", 6, 5), ("r", 1, 0))
# Black quiet promotion: (6,5)->(7,4) or (7,6).
F_BLACK_QUIET_PROMO = sparse(("b", 6, 5), ("r", 1, 0))
# Red moves (3,0)->(2,1) and leaves the black king at (0,1) with no legal move at all.
F_RED_STUCK = sparse(("B", 0, 1), ("r", 1, 0), ("r", 1, 2), ("r", 2, 3), ("r", 3, 0))
# Black to move and already stuck (king at (7,6) boxed in by three red men).
F_BLACK_STUCK = sparse(("B", 7, 6), ("r", 6, 5), ("r", 6, 7), ("r", 5, 4))
# Red's jump takes black's last piece: immediate user win by captured_all.
F_RED_WIPES = sparse(("r", 5, 2), ("b", 4, 3))
# Black's jump takes red's last piece: immediate bot win by captured_all.
F_BLACK_WIPES = sparse(("b", 2, 5), ("r", 3, 4))
# AI black double jump: (2,5)x(3,4)->(4,3)x(5,2)->(6,1).
F_AI_CHAIN = sparse(("b", 2, 5), ("b", 0, 7), ("r", 3, 4), ("r", 5, 2), ("r", 7, 6))
# AI black has two capture choices: (2,1) chain for 2 pieces vs (0,7) for only 1.
F_AI_CHOICE = sparse(
    ("b", 2, 1), ("b", 0, 7), ("r", 3, 2), ("r", 5, 4), ("r", 1, 6), ("r", 7, 0),
)
# AI black quiet move: (4,3)->(5,4) hangs the man to (6,5); (4,3)->(5,2) is safe.
F_AI_HANG = sparse(("b", 4, 3), ("r", 6, 5))
# Two lone kings for the forty-half-move draw (they shuffle harmlessly).
F_DRAW = sparse(("R", 7, 0), ("B", 0, 7))


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
class CheckersTestMixin:
    def setUp(self):
        self.game = CheckersGame()
        self.rng = random.Random(20261222)

    # -- state builders ---------------------------------------------------
    def fresh(self, board=None, next_turn="human", **overrides):
        data = self.game.start({}, random.Random(1))
        if board is not None:
            data["board"] = copy.deepcopy(board)
        data["next"] = next_turn
        data.update(overrides)
        return data

    def pvp(self, board=None, next_turn="human", names=NAMES, **overrides):
        data = self.game.start({"pvp": True, "seat_names": list(names)}, random.Random(1))
        if board is not None:
            data["board"] = copy.deepcopy(board)
        data["next"] = next_turn
        data.update(overrides)
        return data

    # -- driving moves ----------------------------------------------------
    def payload(self, frm, to):
        return json.dumps({"action": "move", "from": list(frm), "to": list(to)})

    def play(self, data, frm, to, rng=None):
        return self.game.advance(data, self.payload(frm, to), rng or self.rng)

    def reject(self, data, payload, *needles):
        """Assert an advance() payload is rejected with zero state mutation."""
        before = copy.deepcopy(data)
        turn = self.game.advance(data, payload, random.Random(9))
        self.assertEqual(data, before, "an illegal payload must not mutate the game")
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertIsInstance(turn.facts, str)
        self.assertTrue(turn.facts.strip())
        for needle in needles:
            self.assertIn(needle, turn.facts)
        return turn

    def legal_pairs(self, data):
        return coords([(m["from"], m["to"]) for m in self.game.public(data)["legal_moves"]])

    def counts(self, data):
        view = self.game.public(data)
        return view["pieces"]["red"]["total"] + view["pieces"]["black"]["total"], view["capture_count"]


# ===========================================================================
# Metadata and static text
# ===========================================================================
class CheckersMetadataTests(CheckersTestMixin, unittest.TestCase):
    def test_contract_metadata(self):
        self.assertEqual(CHECKERS_KEYS, ("checkers",))
        self.assertTrue(issubclass(CheckersGame, Game))
        self.assertEqual(CheckersGame.name, "西洋跳棋")
        self.assertEqual(CheckersGame.short_name, "跳棋")
        self.assertEqual(CheckersGame.icon, "跳")
        self.assertIs(CheckersGame.category, BOARD_GAMES)
        self.assertEqual(CheckersGame.duration, "5–10 分钟")
        self.assertEqual(CheckersGame.web_script, "games/checkers.js")
        self.assertTrue({"跳棋", "checkers", "draughts"} <= set(CheckersGame.aliases))
        self.assertTrue(CheckersGame.companion_speech)
        self.assertEqual(set(CheckersGame.player_roles), {"human", "ai"})
        self.assertIn("红", CheckersGame.player_roles["human"])
        self.assertIn("黑", CheckersGame.player_roles["ai"])
        controls = CheckersGame().controls({})
        self.assertEqual(controls["type"], "custom")
        self.assertEqual(controls["concede_label"], "认输")
        self.assertEqual(controls["again_label"], "再来一局")

    def test_description_fits_two_line_game_card(self):
        description = CheckersGame.description
        self.assertIsInstance(description, str)
        self.assertGreaterEqual(len(description.strip()), 8)
        self.assertLessEqual(len(description), 28, "library cards clip .library-description at two lines")
        self.assertNotIn("\n", description)

    def test_quick_messages_are_complete(self):
        messages = CheckersGame.quick_messages
        self.assertIsInstance(messages, tuple)
        self.assertGreaterEqual(len(messages), 3)
        for item in messages:
            self.assertEqual(len(item), 2)
            label, prompt = item
            self.assertTrue(isinstance(label, str) and label.strip())
            self.assertTrue(isinstance(prompt, str) and len(prompt.strip()) >= 6)

    def test_aliases_do_not_collide_with_registered_games(self):
        from astrbot_plugin_play_together.games import GAMES, game_terms

        own = game_terms("checkers", CheckersGame)
        for key, handler in GAMES.items():
            if key == "checkers":
                continue
            self.assertTrue(own.isdisjoint(game_terms(key, handler)),
                            f"alias collision between checkers and {key}")

    def test_module_does_not_import_the_registry(self):
        source = Path(checkers_module.__file__).read_text(encoding="utf-8")
        for forbidden in ("from .games", "from .framework", "PVP_GAMES", "from .main", "from .state"):
            self.assertNotIn(forbidden, source)

    def test_opening_solo_explains_all_core_rules(self):
        data = self.game.start({}, random.Random(1))
        turn = self.game.opening(data)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        for phrase in ("你执红方", "我执黑方", "先手", "后手", "有吃子机会必须吃", "连跳",
                       "升王", "升王这一步就结束", "短王", "40 个半回合", "和"):
            self.assertIn(phrase, turn.facts, phrase)
        self.assertNotIn("双人", turn.facts)
        self.assertNotIn("国际跳棋", turn.facts)
        self.assertNotIn("长王", turn.facts)

    def test_opening_pvp_uses_seat_names_without_solo_wording(self):
        data = self.pvp()
        turn = self.game.opening(data)
        self.assertTrue(turn.generated)
        for phrase in ("双人", NAMES[0], NAMES[1], "红方", "黑方", "先手", "后手", "必须吃",
                       "升王这一步就结束", "40 个半回合", "和"):
            self.assertIn(phrase, turn.facts, phrase)
        for phrase in ("伙伴", "我执", "你执", " AI"):
            self.assertNotIn(phrase, turn.facts, phrase)

    def test_instructions_solo_and_pvp(self):
        solo = self.game.instructions(self.game.start({}, random.Random(1)))
        for phrase in ("English draughts", "美式跳棋", "短王", "8×8", "有吃子机会必须吃子",
                       "升王这一手立刻结束", "不能沿斜线走多格", "40 个半回合", "和棋",
                       "吃光对方", "合法着法"):
            self.assertIn(phrase, solo, phrase)
        self.assertNotIn("国际跳棋", solo)
        self.assertNotIn("长王", solo)
        pvp = self.game.instructions(self.pvp())
        for phrase in ("双人对战", NAMES[0], NAMES[1], "红方", "黑方", "必须吃子", "40 个半回合"):
            self.assertIn(phrase, pvp, phrase)
        for phrase in ("伙伴", "AI伙伴", "你执"):
            self.assertNotIn(phrase, pvp, phrase)

    def test_instructions_describe_piece_encoding_and_short_king(self):
        text = self.game.instructions(self.game.start({}, random.Random(1)))
        for phrase in ("English draughts", "美式跳棋", "短王", "行 1–8 从上到下",
                       "列 1–8 从左到右", "有吃子机会必须吃子", "不能换子", "升王这一手立刻结束"):
            self.assertIn(phrase, text, phrase)


# ===========================================================================
# Start state, public projection and corruption resistance
# ===========================================================================
class CheckersStartPublicTests(CheckersTestMixin, unittest.TestCase):
    def test_start_initial_layout(self):
        data = self.game.start({}, random.Random(1))
        board = data["board"]
        self.assertEqual(len(board), 8)
        for line in board:
            self.assertEqual(len(line), 8)
        for row in range(8):
            for col in range(8):
                if (row + col) % 2 == 0:
                    self.assertEqual(board[row][col], EMPTY, f"light square {(row, col)} must stay empty")
        red = {(r, c) for r in range(8) for c in range(8) if board[r][c] == RED_MAN}
        black = {(r, c) for r in range(8) for c in range(8) if board[r][c] == BLACK_MAN}
        expected_red = {(r, c) for r in range(5, 8) for c in range(8) if (r + c) % 2 == 1}
        expected_black = {(r, c) for r in range(0, 3) for c in range(8) if (r + c) % 2 == 1}
        self.assertEqual(red, expected_red)
        self.assertEqual(black, expected_black)
        self.assertEqual(len(red), 12)
        self.assertEqual(len(black), 12)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["outcome"], "")
        self.assertIs(data["finished"], False)
        self.assertIsNone(data["chain"])
        self.assertIsNone(data["last_move"])
        self.assertEqual(data["recent_moves"], [])
        self.assertEqual(data["move_count"], 0)
        self.assertEqual(data["capture_count"], 0)
        self.assertEqual(data["no_progress"], 0)
        self.assertNotIn("pvp", data)
        self.assertEqual(data["end_reason"], "")

    def test_initial_legal_moves(self):
        data = self.game.start({}, random.Random(1))
        view = self.game.public(data)
        expected = coords([
            ((5, 0), (4, 1)),
            ((5, 2), (4, 1)), ((5, 2), (4, 3)),
            ((5, 4), (4, 3)), ((5, 4), (4, 5)),
            ((5, 6), (4, 5)), ((5, 6), (4, 7)),
        ])
        self.assertEqual(coords([(m["from"], m["to"]) for m in view["legal_moves"]]), expected)
        self.assertEqual(len(view["legal_moves"]), 7)
        for move in view["legal_moves"]:
            self.assertEqual(set(move), LEGAL_KEYS)
            self.assertIs(move["capture"], False)
            self.assertEqual(move["captured"], [])
            self.assertIs(move["promoted"], False)
            self.assertEqual(move["seat"], 0)
        self.assertTrue((3, 4) not in [tuple(m["to"]) for m in view["legal_moves"]])

    def test_initial_public_allowlist_and_values(self):
        data = self.game.start({}, random.Random(1))
        view = self.game.public(data)
        self.assertEqual(set(view), SOLO_PUBLIC_KEYS)
        self.assertNotIn("pvp", view)
        self.assertNotIn("seat_names", view)
        for private in ("turn", "pvp", "seat_names", "outcome_reason"):
            if private in ("turn",):
                self.assertNotIn(private, view)
        self.assertEqual(view["game_name"], "西洋跳棋")
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["outcome"], "")
        self.assertIs(view["finished"], False)
        self.assertIsNone(view["chain"])
        self.assertIsNone(view["last_move"])
        self.assertEqual(view["recent_moves"], [])
        self.assertEqual(view["move_count"], 0)
        self.assertEqual(view["capture_count"], 0)
        self.assertEqual(view["no_progress"], 0)
        self.assertEqual(view["pieces"], {
            "red": {"men": 12, "kings": 0, "total": 12},
            "black": {"men": 12, "kings": 0, "total": 12},
        })
        self.assertEqual(view["sides"], ["红方", "黑方"])
        self.assertEqual(view["rules"], self.game.instructions(data))
        self.assertIn("1=红兵", view["coordinates"])
        self.assertIn("行+列", view["coordinates"])
        self.assertEqual(view["end_reason"], "")
        json.dumps(view, ensure_ascii=False)
        # viewer never changes the public projection (no hidden AI information).
        self.assertEqual(self.game.public(data, "ai"), view)
        self.assertEqual(self.game.public(data, None), view)
        self.assertEqual(self.game.public(data, 123), view)

    def test_public_is_a_deep_copy(self):
        data = self.game.start({}, random.Random(1))
        self.play(data, (5, 2), (4, 3))
        snapshot = copy.deepcopy(data)
        view = self.game.public(data)
        view["board"][0][1] = 99
        view["board"][4][3] = 0
        view["legal_moves"].append({"from": [0, 0], "to": [1, 1], "capture": False,
                                    "captured": [], "promoted": False, "seat": 0})
        view["legal_moves"][0]["captured"].append([7, 7])
        view["last_move"]["captured"].append([6, 6])
        view["last_move"]["path"].append([5, 5])
        view["recent_moves"][0]["seat"] = 1
        view["recent_moves"].append({"bogus": True})
        view["pieces"]["red"]["men"] = 99
        view["sides"].append("白方")
        self.assertEqual(data, snapshot)

    def test_chain_public_copy_does_not_alias_private_state(self):
        data = self.fresh(F_DOUBLE)
        self.play(data, (5, 2), (3, 4))
        self.assertIsNotNone(data["chain"])
        snapshot = copy.deepcopy(data)
        view = self.game.public(data)
        self.assertIsNotNone(view["chain"])
        view["chain"]["at"][0] = 7
        view["chain"]["captured"][0][0] = 7
        view["chain"]["path"].append([0, 0])
        view["legal_moves"][0]["to"][0] = 7
        view["legal_moves"][0]["captured"][0][0] = 7
        view["last_move"]["path"][0][0] = 7
        self.assertEqual(data, snapshot)

    def test_start_accepts_pvp_config_and_ignores_solo_junk(self):
        solo = self.game.start({"seat_names": ["A", "B"], "pvp": False, "difficulty": "x"}, random.Random(1))
        self.assertNotIn("pvp", solo)
        self.assertNotIn("seat_names", solo)
        self.assertNotIn("pvp", self.game.public(solo))
        pvp = self.game.start({"pvp": True, "seat_names": [" 甲 ", "乙"]}, random.Random(1))
        self.assertIs(pvp["pvp"], True)
        self.assertEqual(pvp["seat_names"], ["甲", "乙"])
        view = self.game.public(pvp)
        self.assertEqual(set(view), PVP_PUBLIC_KEYS)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], ["甲", "乙"])
        defaulted = self.game.start({"pvp": True}, random.Random(1))
        self.assertEqual(self.game.public(defaulted)["seat_names"], ["玩家 1", "玩家 2"])

    def test_pieces_summary_reflects_board(self):
        data = self.fresh(F_PROMO_JUMP)
        view = self.game.public(data)
        self.assertEqual(view["pieces"]["red"], {"men": 1, "kings": 0, "total": 1})
        self.assertEqual(view["pieces"]["black"], {"men": 2, "kings": 0, "total": 2})
        self.play(data, (2, 1), (0, 3))
        view = self.game.public(data)
        self.assertEqual(view["pieces"]["red"], {"men": 0, "kings": 1, "total": 1})
        self.assertEqual(view["pieces"]["black"], {"men": 1, "kings": 0, "total": 1})

    def test_public_corrupt_inputs_never_raise(self):
        initial = self.game.start({}, random.Random(1))["board"]
        cases = [
            None, [], "x", 7, {}, {"board": "oops"}, {"board": [[0] * 8] * 3},
            {"board": [[99] * 8 for _ in range(8)]},
            {"board": initial, "status": "weird", "next": "weird"},
            {"board": initial, "status": "playing", "next": "finished"},
            {"board": initial, "status": "user_won", "outcome": "bogus", "next": "human",
             "chain": {"seat": 0, "at": [5, 2]}, "legal_moves": "junk"},
            {"board": initial, "status": "stopped", "end_reason": "resigned"},
            {"board": initial, "move_count": "100", "capture_count": -3, "no_progress": 999},
            {"board": initial, "move_count": True, "capture_count": True, "no_progress": -4},
            {"board": initial, "legal_moves": "nope", "last_move": {"seat": 9},
             "recent_moves": [{}, 3, {"seat": 0, "from": [0, 0], "to": [8, 8]}, None]},
            {"board": initial, "chain": "bad"},
            {"board": initial, "chain": {"seat": 0, "at": [5, 2], "from": [5, 2],
                                         "path": "bad", "captured": "bad", "jumps": "x"}},
            {"board": initial, "pvp": True, "seat_names": ["", 5, "x"]},
            {"board": initial, "pvp": "yes", "seat_names": "nope"},
            {"board": initial, "status": "draw", "outcome": "", "finished": True,
             "next": "finished", "end_reason": "forty_moves"},
        ]
        for source in cases:
            with self.subTest(source=repr(source)[:90]):
                view = self.game.public(source)
                expected_keys = PVP_PUBLIC_KEYS if isinstance(source, dict) and source.get("pvp") else SOLO_PUBLIC_KEYS
                self.assertEqual(set(view), expected_keys)
                self.assertIsInstance(view["board"], list)
                self.assertEqual(len(view["board"]), 8)
                for row in view["board"]:
                    self.assertEqual(len(row), 8)
                    for value in row:
                        self.assertIn(value, (0, 1, 2, 3, 4))
                self.assertIn(view["next"], ("human", "ai", "finished"))
                self.assertIn(view["status"], ("playing", "user_won", "bot_won", "draw", "stopped"))
                self.assertIsInstance(view["finished"], bool)
                self.assertIsInstance(view["legal_moves"], list)
                self.assertTrue(0 <= view["no_progress"] <= DRAW_HALF_MOVES)
                self.assertIsInstance(view["move_count"], int)
                self.assertGreaterEqual(view["move_count"], 0)
                self.assertIsInstance(view["capture_count"], int)
                self.assertGreaterEqual(view["capture_count"], 0)
                self.assertLessEqual(len(view["recent_moves"]), RECENT_LIMIT)
                self.assertIsInstance(view["rules"], str)
                self.assertTrue(view["rules"])
                self.assertEqual(view["sides"], ["红方", "黑方"])
                if view["finished"]:
                    self.assertEqual(view["next"], "finished")
                    self.assertEqual(view["legal_moves"], [])
                    self.assertIsNone(view["chain"])
                total = view["pieces"]["red"]["total"] + view["pieces"]["black"]["total"]
                self.assertEqual(total, sum(1 for row in view["board"] for v in row if v))
                json.dumps(view, ensure_ascii=False)

    def test_public_corrupt_specifics(self):
        initial = self.game.start({}, random.Random(1))["board"]
        view = self.game.public({"board": initial, "move_count": "100", "capture_count": -3,
                                 "no_progress": 999})
        self.assertEqual(view["move_count"], 0)
        self.assertEqual(view["capture_count"], 0)
        self.assertEqual(view["no_progress"], 40)
        view = self.game.public({"board": initial, "pvp": True, "seat_names": ["", 5, "x"]})
        self.assertEqual(view["seat_names"], ["玩家 1", "玩家 2"])
        view = self.game.public({"board": initial, "status": "user_won", "next": "human",
                                 "outcome": "bogus"})
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["outcome"], "user_won")
        self.assertIs(view["finished"], True)
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["legal_moves"], [])
        view = self.game.public({"board": initial, "status": "stopped", "end_reason": "resigned"})
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["end_reason"], "")
        # Pieces on light squares are dropped; garbage values become empty.
        dirty = [[0] * 8 for _ in range(8)]
        dirty[0][0] = RED_MAN       # light square
        dirty[0][1] = 4             # valid black king
        dirty[1][2] = 99            # invalid
        dirty[2][2] = True          # bool is not a piece code
        view = self.game.public({"board": dirty})
        self.assertEqual(view["board"][0][0], 0)
        self.assertEqual(view["board"][0][1], BLACK_KING)
        self.assertEqual(view["board"][1][2], 0)
        self.assertEqual(view["board"][2][2], 0)
        self.assertEqual(view["pieces"]["black"], {"men": 0, "kings": 1, "total": 1})

    def test_public_filters_unknown_history_fields(self):
        initial = self.game.start({}, random.Random(1))["board"]
        raw = {"seat": 0, "from": [5, 2], "to": [4, 3], "captured": [], "promoted": False,
               "secret": "leak", "path": [[5, 2], [4, 3]], "jumps": 0, "chain": False}
        view = self.game.public({
            "board": initial, "move_count": 1,
            "last_move": raw,
            "recent_moves": [raw, {"seat": 99, "from": [0, 0], "to": [1, 1]}],
            "ai_plan": ["secret"], "turn": {"secret": True}, "pvp": False,
        })
        self.assertEqual(set(view["last_move"]), MOVE_KEYS)
        self.assertEqual(set(view["recent_moves"][0]), MOVE_KEYS)
        self.assertEqual(len(view["recent_moves"]), 1)
        dumped = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("secret", dumped)
        self.assertNotIn("ai_plan", dumped)
        self.assertNotIn("turn", view)
        # Malformed from/to are dropped; a missing last_move falls back to recent[-1].
        view = self.game.public({"board": initial, "last_move": {"seat": 0, "from": [0, 0], "to": "x"},
                                 "recent_moves": [raw]})
        self.assertEqual(view["last_move"]["to"], [4, 3])
        self.assertEqual(len(view["recent_moves"]), 1)

    def test_public_terminal_view_for_all_outcomes(self):
        for status in ("user_won", "bot_won", "draw", "stopped"):
            with self.subTest(status=status):
                data = self.fresh(F_DRAW, status=status, outcome=status, finished=True,
                                  next="finished", end_reason="forty_moves" if status == "draw" else "")
                view = self.game.public(data)
                self.assertEqual(view["status"], status)
                self.assertEqual(view["outcome"], status)
                self.assertIs(view["finished"], True)
                self.assertEqual(view["next"], "finished")
                self.assertEqual(view["legal_moves"], [])
                self.assertIsNone(view["chain"])
                self.assertEqual(view["end_reason"], "forty_moves" if status == "draw" else "")
        # A finished state's stored next="human" must not re-open legal moves.
        data = self.fresh(F_DRAW, status="user_won", outcome="user_won", finished=True, next="human")
        view = self.game.public(data)
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["legal_moves"], [])

    def test_public_chain_is_validated(self):
        data = self.fresh(F_DOUBLE)
        self.play(data, (5, 2), (3, 4))
        view = self.game.public(data)
        chain = view["chain"]
        self.assertEqual(set(chain), {"seat", "at", "from", "path", "captured", "jumps"})
        self.assertEqual(chain["seat"], 0)
        self.assertEqual(chain["at"], [3, 4])
        self.assertEqual(chain["from"], [5, 2])
        self.assertEqual(chain["path"], [[5, 2], [3, 4]])
        self.assertEqual(chain["captured"], [[4, 3]])
        self.assertEqual(chain["jumps"], 1)
        self.assertEqual(self.legal_pairs(data), [((3, 4), (1, 6))])
        # A chain whose seat does not match `next` is ignored.
        bad = self.fresh(F_DOUBLE, chain={"seat": 1, "at": [5, 2], "from": [5, 2]})
        view = self.game.public(bad)
        self.assertIsNone(view["chain"])
        self.assertEqual(len(view["legal_moves"]), 1)  # normal red jump at the start
        # A chain pointing at an empty / wrong-side square is ignored.
        bad = self.fresh(F_DOUBLE, chain={"seat": 0, "at": [0, 0], "from": [5, 2]})
        self.assertIsNone(self.game.public(bad)["chain"])
        bad = self.fresh(F_DOUBLE, chain={"seat": 0, "at": [4, 3], "from": [5, 2]})
        self.assertIsNone(self.game.public(bad)["chain"])
        # A chain whose piece cannot jump is ignored.
        bad = self.fresh(F_DOUBLE, chain={"seat": 0, "at": [7, 0], "from": [7, 0]})
        self.assertIsNone(self.game.public(bad)["chain"])

    def test_public_counters_track_real_play(self):
        data = self.fresh(F_CAPTURE)
        view = self.game.public(data)
        self.assertEqual(view["no_progress"], 0)
        self.play(data, (5, 2), (3, 4))
        view = self.game.public(data)
        self.assertEqual(view["move_count"], 1)
        self.assertEqual(view["capture_count"], 1)
        self.assertEqual(view["no_progress"], 0)
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["outcome"], "")
        self.assertIs(view["finished"], False)
        # public pieces/counters are derived from the board, not copied from stale dicts.
        data["pieces"] = {"red": {"men": 0, "kings": 0, "total": 0}}
        data["legal_moves"] = "bogus"
        view = self.game.public(data)
        self.assertEqual(view["pieces"]["red"]["total"], 2)
        self.assertEqual(view["pieces"]["black"]["total"], 1)
        self.assertEqual(len(view["legal_moves"]), 2)  # black's quiet moves (0,1)->(1,0)/(1,2)


# ===========================================================================
# Movement, captures, chains, promotion, terminal outcomes
# ===========================================================================
class CheckersMovementTests(CheckersTestMixin, unittest.TestCase):
    def test_red_man_steps_forward_and_rejects_backward(self):
        data = self.fresh(sparse(("r", 4, 3), ("r", 7, 0), ("b", 0, 1)))
        turn = self.play(data, (4, 3), (3, 2))
        self.assertFalse(turn.finished)
        self.assertEqual(data["board"][3][2], RED_MAN)
        self.assertEqual(data["board"][4][3], EMPTY)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["no_progress"], 1)
        self.assertEqual(data["last_move"], {
            "seat": 0, "from": [4, 3], "to": [3, 2], "path": [[4, 3], [3, 2]],
            "captured": [], "promoted": False, "chain": False, "jumps": 0,
        })
        self.assertIn("你把", turn.facts)
        self.assertIn("红兵", turn.facts)
        self.assertIn("从第 5 行第 4 列走到第 4 行第 3 列", turn.facts)
        self.assertIn("轮到我想一想", turn.facts)
        # a man may not step backwards (row increasing for red).
        data2 = self.fresh(sparse(("r", 4, 3), ("b", 0, 1)))
        self.reject(data2, self.payload((4, 3), (5, 2)), "兵不能后退")
        self.reject(data2, self.payload((4, 3), (5, 4)), "兵不能后退")

    def test_black_man_steps_forward_only(self):
        data = self.pvp(sparse(("b", 3, 2), ("r", 7, 6)), next_turn="ai")
        turn = self.play(data, (3, 2), (4, 1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["board"][4][1], BLACK_MAN)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["last_move"]["seat"], 1)
        self.assertEqual(data["move_count"], 1)
        data2 = self.pvp(sparse(("b", 3, 2), ("r", 7, 6)), next_turn="ai")
        self.reject(data2, self.payload((3, 2), (2, 1)), "兵不能后退")
        self.reject(data2, self.payload((3, 2), (2, 3)), "兵不能后退")

    def test_king_steps_in_all_four_diagonals(self):
        for target in ((3, 2), (3, 4), (5, 2), (5, 4)):
            with self.subTest(target=target):
                data = self.fresh(sparse(("R", 4, 3), ("B", 0, 7)), next_turn="human")
                turn = self.play(data, (4, 3), target)
                self.assertFalse(turn.finished)
                self.assertEqual(data["board"][target[0]][target[1]], RED_KING)
                self.assertEqual(data["board"][4][3], EMPTY)
                self.assertEqual(data["next"], "ai")

    def test_short_king_cannot_slide(self):
        data = self.fresh(sparse(("R", 4, 3), ("B", 0, 7)))
        self.reject(data, self.payload((4, 3), (1, 0)), "短王", "不能连走多格")
        self.reject(data, self.payload((4, 3), (2, 5)), "短王", "不能连走多格")
        data = self.fresh(sparse(("R", 2, 1), ("B", 0, 7)))
        self.reject(data, self.payload((2, 1), (0, 3)), "短王", "不能连走多格")

    def test_black_king_moves_and_cannot_slide(self):
        data = self.pvp(sparse(("B", 3, 4), ("r", 7, 0)), next_turn="ai")
        turn = self.play(data, (3, 4), (4, 3))
        self.assertFalse(turn.finished)
        self.assertEqual(data["board"][4][3], BLACK_KING)
        data2 = self.pvp(sparse(("B", 3, 4), ("r", 7, 0)), next_turn="ai")
        self.reject(data2, self.payload((3, 4), (6, 7)), "短王")
        self.reject(data2, self.payload((3, 4), (1, 2)), "短王")

    def test_mandatory_capture_rejects_quiet_move(self):
        data = self.fresh(F_CAPTURE)
        view = self.game.public(data)
        self.assertEqual(len(view["legal_moves"]), 1)
        self.assertIs(view["legal_moves"][0]["capture"], True)
        self.assertEqual(view["legal_moves"][0]["from"], [5, 2])
        self.assertEqual(view["legal_moves"][0]["to"], [3, 4])
        self.assertEqual(view["legal_moves"][0]["captured"], [[4, 3]])
        self.assertIs(view["legal_moves"][0]["promoted"], False)
        # A quiet move with the capturing piece and with another piece is refused.
        self.reject(data, self.payload((5, 2), (4, 1)), "有吃子机会，必须吃子")
        self.reject(data, self.payload((7, 0), (6, 1)), "有吃子机会，必须吃子")

    def test_capture_is_applied_and_counters_update(self):
        data = self.fresh(F_CAPTURE)
        turn = self.play(data, (5, 2), (3, 4))
        self.assertFalse(turn.finished)
        board = data["board"]
        self.assertEqual(board[3][4], RED_MAN)
        self.assertEqual(board[4][3], EMPTY)
        self.assertEqual(board[5][2], EMPTY)
        self.assertEqual(board[0][1], BLACK_MAN)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["capture_count"], 1)
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["no_progress"], 0)
        self.assertIsNone(data["chain"])
        self.assertEqual(data["last_move"], {
            "seat": 0, "from": [5, 2], "to": [3, 4], "path": [[5, 2], [3, 4]],
            "captured": [[4, 3]], "promoted": False, "chain": False, "jumps": 1,
        })
        self.assertEqual(data["recent_moves"], [data["last_move"]])
        for phrase in ("跳到", "吃掉黑兵", "第 5 行第 4 列", "轮到我想一想"):
            self.assertIn(phrase, turn.facts)
        self.assertEqual(self.counts(data), (3, 1))

    def test_red_man_captures_backwards(self):
        data = self.fresh(F_BACK_CAPTURE)
        view = self.game.public(data)
        self.assertEqual(self.legal_pairs(data), [((3, 4), (5, 2))])
        self.assertIs(view["legal_moves"][0]["capture"], True)
        self.reject(data, self.payload((3, 4), (2, 3)), "有吃子机会，必须吃子")
        turn = self.play(data, (3, 4), (5, 2))
        self.assertFalse(turn.finished)
        self.assertEqual(data["board"][5][2], RED_MAN)
        self.assertEqual(data["board"][4][3], EMPTY)
        self.assertEqual(data["board"][3][4], EMPTY)
        self.assertEqual(data["capture_count"], 1)
        self.assertEqual(data["next"], "ai")

    def test_black_man_captures_forward_and_backward(self):
        data = self.pvp(F_BLACK_FORWARD, next_turn="ai")
        view = self.game.public(data)
        self.assertEqual(self.legal_pairs(data), [((2, 3), (4, 5))])
        self.assertIs(view["legal_moves"][0]["capture"], True)
        self.reject(data, self.payload((2, 3), (3, 2)), "有吃子机会，必须吃子")
        self.reject(data, self.payload((0, 1), (1, 0)), "有吃子机会，必须吃子")
        turn = self.play(data, (2, 3), (4, 5))
        self.assertFalse(turn.finished)
        self.assertEqual(data["board"][4][5], BLACK_MAN)
        self.assertEqual(data["board"][3][4], EMPTY)
        self.assertEqual(data["capture_count"], 1)
        self.assertEqual(data["next"], "human")
        self.assertIn("阿黑", turn.facts)
        self.assertIn("轮到阿红", turn.facts)

        back = self.pvp(F_BLACK_BACK, next_turn="ai")
        self.assertEqual(self.legal_pairs(back), [((5, 4), (3, 2))])
        turn = self.play(back, (5, 4), (3, 2))
        self.assertFalse(turn.finished)
        self.assertEqual(back["board"][3][2], BLACK_MAN)
        self.assertEqual(back["board"][4][3], EMPTY)
        self.assertEqual(back["next"], "human")

    def test_capture_over_own_piece_or_empty_is_refused(self):
        data = self.fresh(sparse(("r", 5, 2), ("r", 4, 3), ("r", 7, 0), ("b", 0, 1)))
        self.reject(data, self.payload((5, 2), (3, 4)), "不能跳过自己的棋子")
        data = self.fresh(sparse(("r", 5, 2), ("r", 7, 0), ("b", 0, 1)))
        self.reject(data, self.payload((5, 2), (3, 4)), "跳吃必须隔着一枚对方棋子")
        data = self.fresh(sparse(("r", 5, 2), ("b", 4, 3), ("b", 2, 5), ("b", 0, 1)))
        self.reject(data, self.payload((5, 2), (1, 6)), "有吃子机会，必须吃子")

    def test_double_jump_chain_is_forced(self):
        data = self.fresh(F_DOUBLE)
        self.assertEqual(self.legal_pairs(data), [((5, 2), (3, 4))])
        turn = self.play(data, (5, 2), (3, 4))
        self.assertFalse(turn.finished)
        # The same side keeps the turn and only the chain piece's continuation is legal.
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["move_count"], 0)
        self.assertEqual(data["capture_count"], 1)
        self.assertEqual(data["no_progress"], 0)
        self.assertEqual(self.legal_pairs(data), [((3, 4), (1, 6))])
        legal = self.game.public(data)["legal_moves"]
        self.assertEqual(len(legal), 1)
        self.assertEqual(legal[0]["from"], [3, 4])
        self.assertEqual(legal[0]["to"], [1, 6])
        self.assertEqual(legal[0]["captured"], [[2, 5]])
        chain = data["chain"]
        self.assertEqual(chain["seat"], 0)
        self.assertEqual(chain["at"], [3, 4])
        self.assertEqual(chain["from"], [5, 2])
        self.assertEqual(chain["path"], [[5, 2], [3, 4]])
        self.assertEqual(chain["captured"], [[4, 3]])
        self.assertEqual(chain["jumps"], 1)
        self.assertEqual(data["last_move"]["to"], [3, 4])
        self.assertEqual(data["last_move"]["path"], [[5, 2], [3, 4]])
        self.assertEqual(data["last_move"]["captured"], [[4, 3]])
        self.assertIs(data["last_move"]["chain"], True)
        self.assertIs(data["last_move"]["promoted"], False)
        self.assertEqual(data["last_move"]["jumps"], 1)
        self.assertEqual(data["recent_moves"], [])
        for phrase in ("还能继续跳", "先把连跳走完", "从第 4 行第 5 列继续跳吃"):
            self.assertIn(phrase, turn.facts)

    def test_chain_rejects_switching_piece_or_stopping(self):
        data = self.fresh(F_DOUBLE)
        self.play(data, (5, 2), (3, 4))
        self.reject(data, self.payload((7, 0), (6, 1)),
                    "先把连跳走完", "不能换别的棋子")
        self.reject(data, self.payload((3, 4), (2, 3)), "连跳还没走完")
        self.reject(data, self.payload((3, 4), (5, 2)), "连跳还没走完")
        self.reject(data, self.payload((3, 4), (1, 2)), "连跳还没走完")
        self.reject(data, self.payload((3, 4), (4, 3)), "连跳还没走完")
        # An obviously illegal payload is still just refused, without losing the chain.
        self.reject(data, self.payload((3, 4), (3, 4)), "连跳还没走完")
        self.reject(data, "not-json", "没看懂")
        # The chain is still intact and can be finished.
        self.assertEqual(self.legal_pairs(data), [((3, 4), (1, 6))])

    def test_chain_completion_updates_turn_and_history(self):
        data = self.fresh(F_DOUBLE)
        self.play(data, (5, 2), (3, 4))
        turn = self.play(data, (3, 4), (1, 6))
        self.assertFalse(turn.finished)
        board = data["board"]
        self.assertEqual(board[1][6], RED_MAN)
        self.assertEqual(board[3][4], EMPTY)
        self.assertEqual(board[4][3], EMPTY)
        self.assertEqual(board[2][5], EMPTY)
        self.assertEqual(board[0][1], BLACK_MAN)
        self.assertIsNone(data["chain"])
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["capture_count"], 2)
        self.assertEqual(data["no_progress"], 0)
        expected_last = {
            "seat": 0, "from": [5, 2], "to": [1, 6],
            "path": [[5, 2], [3, 4], [1, 6]],
            "captured": [[4, 3], [2, 5]],
            "promoted": False, "chain": True, "jumps": 2,
        }
        self.assertEqual(data["last_move"], expected_last)
        self.assertEqual(data["recent_moves"], [expected_last])
        for phrase in ("连跳完成", "共吃 2 枚", "轮到我想一想"):
            self.assertIn(phrase, turn.facts)

    def test_triple_jump_completes_in_three_hops(self):
        data = self.fresh(F_TRIPLE)
        self.assertEqual(self.legal_pairs(data), [((7, 2), (5, 4))])
        self.play(data, (7, 2), (5, 4))
        self.assertEqual(self.legal_pairs(data), [((5, 4), (3, 6))])
        self.assertEqual(data["capture_count"], 1)
        self.assertEqual(data["move_count"], 0)
        self.play(data, (5, 4), (3, 6))
        self.assertEqual(self.legal_pairs(data), [((3, 6), (1, 4))])
        self.assertEqual(data["capture_count"], 2)
        self.assertEqual(data["move_count"], 0)
        turn = self.play(data, (3, 6), (1, 4))
        self.assertFalse(turn.finished)
        self.assertIsNone(data["chain"])
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["capture_count"], 3)
        self.assertEqual(data["board"][1][4], RED_MAN)
        self.assertEqual(data["last_move"]["path"], [[7, 2], [5, 4], [3, 6], [1, 4]])
        self.assertEqual(data["last_move"]["captured"], [[6, 3], [4, 5], [2, 5]])
        self.assertEqual(data["last_move"]["jumps"], 3)
        self.assertIs(data["last_move"]["chain"], True)
        self.assertIn("共吃 3 枚", turn.facts)

    def test_promotion_ends_turn_even_with_more_king_jumps(self):
        data = self.fresh(F_PROMO_JUMP)
        self.assertEqual(self.legal_pairs(data), [((2, 1), (0, 3))])
        turn = self.play(data, (2, 1), (0, 3))
        self.assertFalse(turn.finished)
        board = data["board"]
        self.assertEqual(board[0][3], RED_KING)
        self.assertEqual(board[1][4], BLACK_MAN, "the new king must not keep jumping")
        self.assertIsNone(data["chain"])
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["capture_count"], 1)
        self.assertEqual(data["no_progress"], 0)
        self.assertEqual(data["last_move"], {
            "seat": 0, "from": [2, 1], "to": [0, 3], "path": [[2, 1], [0, 3]],
            "captured": [[1, 2]], "promoted": True, "chain": False, "jumps": 1,
        })
        self.assertIn("升王", turn.facts)
        self.assertIn("升王后这一步就结束", turn.facts)
        self.assertIn("轮到我想一想", turn.facts)
        # Black's legal moves are ordinary quiet moves; red's would-be king jump
        # (0,3)x(1,4)->(2,5) must not be offered.
        self.assertEqual(self.legal_pairs(data), [((1, 4), (2, 3)), ((1, 4), (2, 5))])
        self.assertNotIn((3, 2), [m["from"] for m in self.game.public(data)["legal_moves"]])

    def test_chain_that_reaches_promotion_stops_immediately(self):
        data = self.fresh(F_PROMO_CHAIN)
        self.assertEqual(self.legal_pairs(data), [((4, 3), (2, 5))])
        self.play(data, (4, 3), (2, 5))
        self.assertEqual(data["next"], "human")
        self.assertIsNotNone(data["chain"])
        self.assertEqual(data["chain"]["at"], [2, 5])
        self.assertEqual(self.legal_pairs(data), [((2, 5), (0, 3))])
        turn = self.play(data, (2, 5), (0, 3))
        self.assertFalse(turn.finished)
        board = data["board"]
        self.assertEqual(board[0][3], RED_KING)
        self.assertEqual(board[1][2], BLACK_MAN, "promotion ends the chain; (1,2) stays")
        self.assertEqual(board[1][4], EMPTY)
        self.assertEqual(board[3][4], EMPTY)
        self.assertIsNone(data["chain"])
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["capture_count"], 2)
        expected_last = {
            "seat": 0, "from": [4, 3], "to": [0, 3],
            "path": [[4, 3], [2, 5], [0, 3]],
            "captured": [[3, 4], [1, 4]],
            "promoted": True, "chain": True, "jumps": 2,
        }
        self.assertEqual(data["last_move"], expected_last)
        self.assertIn("升王后这一步就结束", turn.facts)
        self.assertIn("共吃 2 枚", turn.facts)
        # It is black's turn: no red king jump (0,3)x(1,2)->(2,1) is exposed.
        moves = self.game.public(data)["legal_moves"]
        self.assertTrue(all(m["seat"] == 1 for m in moves))
        self.assertNotIn([0, 3], [m["from"] for m in moves])
        self.assertEqual(coords([(m["from"], m["to"]) for m in moves]),
                         [((1, 2), (2, 1)), ((1, 2), (2, 3))])

    def test_quiet_promotion_resets_no_progress(self):
        data = self.fresh(F_QUIET_PROMO, no_progress=5)
        turn = self.play(data, (1, 2), (0, 1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["board"][0][1], RED_KING)
        self.assertEqual(data["board"][1][2], EMPTY)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["no_progress"], 0)
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["capture_count"], 0)
        self.assertEqual(data["last_move"], {
            "seat": 0, "from": [1, 2], "to": [0, 1], "path": [[1, 2], [0, 1]],
            "captured": [], "promoted": True, "chain": False, "jumps": 0,
        })
        self.assertIn("升王", turn.facts)

    def test_black_promotion_via_capture(self):
        data = self.pvp(F_BLACK_PROMO_CAPTURE, next_turn="ai")
        self.assertEqual(self.legal_pairs(data), [((5, 4), (7, 6))])
        turn = self.play(data, (5, 4), (7, 6))
        self.assertFalse(turn.finished)
        self.assertEqual(data["board"][7][6], BLACK_KING)
        self.assertEqual(data["board"][6][5], EMPTY)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["capture_count"], 1)
        self.assertEqual(data["last_move"]["promoted"], True)
        self.assertEqual(data["last_move"]["seat"], 1)
        self.assertEqual(data["last_move"]["captured"], [[6, 5]])
        self.assertIn("阿黑", turn.facts)
        self.assertIn("升王", turn.facts)
        self.assertIn("轮到阿红", turn.facts)

    def test_black_quiet_promotion(self):
        data = self.pvp(F_BLACK_QUIET_PROMO, next_turn="ai")
        self.assertEqual(coords([(m["from"], m["to"]) for m in self.game.public(data)["legal_moves"]]),
                         [((6, 5), (7, 4)), ((6, 5), (7, 6))])
        turn = self.play(data, (6, 5), (7, 4))
        self.assertFalse(turn.finished)
        self.assertEqual(data["board"][7][4], BLACK_KING)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["last_move"]["promoted"], True)
        self.assertEqual(data["last_move"]["jumps"], 0)
        self.assertIs(data["last_move"]["chain"], False)
        self.assertEqual(data["no_progress"], 0)
        self.assertIn("升王", turn.facts)

    def test_red_move_that_stalemates_black_wins_by_no_moves(self):
        data = self.fresh(F_RED_STUCK)
        view = self.game.public(data)
        self.assertIn(((3, 0), (2, 1)), coords([(m["from"], m["to"]) for m in view["legal_moves"]]))
        turn = self.play(data, (3, 0), (2, 1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["outcome"], "user_won")
        self.assertIs(data["finished"], True)
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["end_reason"], "no_moves")
        self.assertEqual(data["move_count"], 1)
        self.assertIn("没有合法着法", turn.facts)
        self.assertIn("你赢下这局", turn.facts)
        self.assertEqual(self.game.public(data)["legal_moves"], [])
        self.assertIsNone(data["chain"])

    def test_capturing_the_last_piece_wins(self):
        data = self.fresh(F_RED_WIPES)
        turn = self.play(data, (5, 2), (3, 4))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["outcome"], "user_won")
        self.assertIs(data["finished"], True)
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["end_reason"], "captured_all")
        self.assertEqual(data["capture_count"], 1)
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["no_progress"], 0)
        self.assertEqual(self.game.public(data)["pieces"]["black"]["total"], 0)
        self.assertIn("棋子已经被吃光", turn.facts)
        self.assertIn("你赢下这局", turn.facts)
        # Any further move is declined without changing the terminal state.
        snapshot = copy.deepcopy(data)
        after = self.game.advance(data, self.payload((3, 4), (2, 3)), random.Random(9))
        self.assertEqual(data, snapshot)
        self.assertIn("已经结束", after.facts)
        self.assertEqual(data["outcome"], "user_won")

    def test_move_count_capture_count_and_quiet_streak(self):
        data = self.pvp(F_CAPTURE, no_progress=5)
        self.play(data, (5, 2), (3, 4))
        self.assertEqual((data["move_count"], data["capture_count"], data["no_progress"]), (1, 1, 0))
        # Black's quiet reply increments no_progress and move_count.
        self.assertIn(((0, 1), (1, 0)), self.legal_pairs(data))
        self.play(data, (0, 1), (1, 0))
        self.assertEqual((data["move_count"], data["capture_count"]), (2, 1))
        self.assertEqual(data["no_progress"], 1)
        # A quiet red move again: the streak counts half-moves (one per player turn).
        self.assertIn(((3, 4), (2, 3)), self.legal_pairs(data))
        self.play(data, (3, 4), (2, 3))
        self.assertEqual(data["no_progress"], 2)
        self.assertEqual(data["move_count"], 3)
        # A capture on the next turn resets the streak immediately.
        capture = self.fresh(F_CAPTURE, no_progress=7)
        self.play(capture, (5, 2), (3, 4))
        self.assertEqual(capture["no_progress"], 0)
        self.assertEqual(capture["capture_count"], 1)

    def test_recent_moves_are_capped_and_ordered(self):
        data = self.pvp(F_DRAW)
        for _ in range(5):  # 40 half-moves would draw; only 20 are played here.
            self.play(data, (7, 0), (6, 1))
            self.play(data, (0, 7), (1, 6))
            self.play(data, (6, 1), (7, 0))
            self.play(data, (1, 6), (0, 7))
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["move_count"], 20)
        self.assertEqual(data["no_progress"], 20)
        self.assertEqual(len(data["recent_moves"]), RECENT_LIMIT)
        self.assertEqual(len(self.game.public(data)["recent_moves"]), RECENT_LIMIT)
        self.assertEqual(data["recent_moves"][-1], data["last_move"])
        self.assertEqual(data["recent_moves"][-1]["seat"], 1)
        self.assertEqual(data["recent_moves"][-2]["seat"], 0)
        for record in data["recent_moves"]:
            self.assertEqual(set(record), MOVE_KEYS)
            self.assertEqual(record["path"][0], record["from"])
            self.assertEqual(record["path"][-1], record["to"])

    def test_advance_accepts_dict_and_algebraic_coordinates(self):
        data = self.fresh(F_CAPTURE)
        turn = self.game.advance(data, {"from": [5, 2], "to": [3, 4]}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["board"][3][4], RED_MAN)
        data = self.fresh(F_CAPTURE)
        turn = self.game.advance(data, {"action": "move", "from": "c6", "to": "e4"}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["board"][3][4], RED_MAN)
        data = self.fresh(F_CAPTURE)
        turn = self.game.advance(data, {"action": "move", "from": {"row": 5, "col": 2},
                                        "to": {"row": 3, "col": 4}}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["board"][3][4], RED_MAN)
        self.assertIn("吃掉黑兵", turn.facts)


# ===========================================================================
# Illegal input: clear Chinese feedback, zero state mutation
# ===========================================================================
class CheckersIllegalInputTests(CheckersTestMixin, unittest.TestCase):
    def test_unparseable_payloads_are_rejected(self):
        data = self.fresh()
        payloads = [
            "", "   ", "hello", "[]", "null", "123", "not json",
            json.dumps({}), json.dumps({"action": "move"}),
            json.dumps({"action": "move", "from": [5, 2]}),
            json.dumps({"action": "resign", "from": [5, 2], "to": [4, 3]}),
            json.dumps({"action": "move", "from": [5], "to": [4, 3]}),
            json.dumps({"action": "move", "from": [5, 2, 0], "to": [4, 3]}),
            json.dumps({"action": "move", "from": [5.0, 2], "to": [4, 3]}),
            json.dumps({"action": "move", "from": [True, 2], "to": [4, 3]}),
            json.dumps({"action": "move", "from": ["5", "2"], "to": ["4", "3"]}),
            json.dumps({"action": "move", "from": [-1, 2], "to": [4, 3]}),
            json.dumps({"action": "move", "from": [5, 2], "to": [8, 3]}),
            json.dumps({"action": "move", "from": "z9", "to": "d5"}),
            json.dumps({"action": "move", "from": "c", "to": "d5"}),
            {"action": "move", "from": "c6", "to": "e4"} if False else None,
            {"action": ["move"], "from": [5, 2], "to": [4, 3]},
            {"from": [5, 2], "to": [4, 3], "extra": "ignored"},
            123, [], ["move"],
        ]
        for payload in payloads:
            if payload is None:
                continue
            with self.subTest(payload=repr(payload)[:60]):
                if payload == {"from": [5, 2], "to": [4, 3], "extra": "ignored"}:
                    # Extra keys are tolerated; this is a legal move.
                    d = self.fresh()
                    turn = self.game.advance(d, payload, random.Random(2))
                    self.assertFalse(turn.finished)
                    self.assertEqual(d["board"][4][3], RED_MAN)
                    continue
                self.reject(data, payload, "没看懂")

    def test_coordinates_on_empty_or_wrong_side(self):
        data = self.fresh(F_CAPTURE)
        self.reject(data, self.payload((4, 1), (3, 0)), "没有棋子")
        self.reject(data, self.payload((4, 3), (3, 4)), "现在轮到红方走子")
        self.reject(data, self.payload((0, 1), (1, 0)), "现在轮到红方走子")

    def test_geometry_messages(self):
        data = self.fresh(sparse(("r", 4, 3), ("r", 7, 0), ("b", 0, 1)))
        self.reject(data, self.payload((4, 3), (4, 3)), "同一格")
        self.reject(data, self.payload((4, 3), (4, 2)), "只能斜着走")
        self.reject(data, self.payload((4, 3), (2, 3)), "只能斜着走")
        self.reject(data, self.payload((4, 3), (2, 1)), "跳吃必须隔着一枚对方棋子")
        self.reject(data, self.payload((4, 3), (2, 5)), "跳吃必须隔着一枚对方棋子")
        data = self.fresh(sparse(("r", 4, 3), ("r", 3, 4), ("r", 7, 0), ("b", 0, 1)))
        self.reject(data, self.payload((4, 3), (3, 4)), "已经有棋子")
        self.reject(data, self.payload((4, 3), (2, 5)), "不能跳过自己的棋子")
        # landing occupied: (4,3)x(3,2) lands on (2,1), which we fill with a black man
        data = self.fresh(sparse(("r", 4, 3), ("b", 3, 2), ("b", 2, 1), ("b", 0, 7)))
        self.reject(data, self.payload((4, 3), (2, 1)), "不是空位，跳不过去")
        data = self.fresh(sparse(("r", 4, 3), ("r", 2, 1), ("r", 7, 0), ("b", 0, 7)))
        self.reject(data, self.payload((4, 3), (2, 1)), "跳吃必须隔着一枚对方棋子")

    def test_out_of_turn_and_illegal_pieces(self):
        data = self.fresh(F_CAPTURE)
        self.play(data, (5, 2), (3, 4))  # now it is the AI's turn (next == "ai")
        self.reject(data, self.payload((0, 1), (1, 0)), "等我走完这一手")
        # In PvP the same position accepts the black move from the "ai" seat.
        data = self.pvp(F_CAPTURE)
        self.play(data, (5, 2), (3, 4))
        self.assertEqual(data["next"], "ai")
        # (pvp accepts any seat at advance() level; the room shell guards the sender)
        turn = self.play(data, (0, 1), (1, 0))
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "human")

    def test_moves_after_finish_are_refused(self):
        data = self.fresh(F_RED_WIPES)
        self.play(data, (5, 2), (3, 4))
        self.assertTrue(data["finished"])
        snapshot = copy.deepcopy(data)
        turn = self.game.advance(data, self.payload((3, 4), (2, 3)), random.Random(9))
        self.assertEqual(data, snapshot)
        self.assertFalse(turn.finished)
        self.assertIn("已经结束", turn.facts)
        self.assertIn("再来一局", turn.facts)

    def test_broken_states_are_rejected_without_crashing(self):
        for bad in (None, [], "x", {}, {"board": "no"}, {"board": [[0] * 8] * 3},
                    {"board": [[99] * 8 for _ in range(8)]}):
            with self.subTest(bad=repr(bad)[:40]):
                turn = self.game.advance(bad, self.payload((5, 2), (4, 3)), random.Random(1))
                self.assertIsInstance(turn, Turn)
                self.assertIn("存档", turn.facts)
                self.assertFalse(turn.finished)

    def test_advance_tolerates_minimal_hand_built_state(self):
        """A bare dict with a valid board can still be played (missing counters default)."""
        data = {"board": copy.deepcopy(F_RED_WIPES), "next": "human", "status": "playing"}
        turn = self.play(data, (5, 2), (3, 4))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["outcome"], "user_won")
        self.assertEqual(data["capture_count"], 1)
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["recent_moves"][-1]["from"], [5, 2])
        self.assertEqual(data["end_reason"], "captured_all")


# ===========================================================================
# Forty-half-move draw and its resets
# ===========================================================================
class CheckersDrawTests(CheckersTestMixin, unittest.TestCase):
    def test_forty_quiet_half_moves_draw(self):
        data = self.pvp(F_DRAW)
        cycle = [((7, 0), (6, 1)), ((0, 7), (1, 6)), ((6, 1), (7, 0)), ((1, 6), (0, 7))]
        for index in range(9):
            for frm, to in cycle:
                turn = self.play(data, frm, to)
                self.assertFalse(turn.finished)
        self.assertEqual(data["move_count"], 36)
        self.assertEqual(data["no_progress"], 36)
        self.assertEqual(data["status"], "playing")
        for frm, to in cycle[:3]:
            self.assertFalse(self.play(data, frm, to).finished)
        self.assertEqual(data["no_progress"], 39)
        self.assertEqual(data["move_count"], 39)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["next"], "ai")
        turn = self.play(data, (1, 6), (0, 7))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["outcome"], "draw")
        self.assertIs(data["finished"], True)
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["end_reason"], "forty_moves")
        self.assertEqual(data["no_progress"], 40)
        self.assertEqual(data["move_count"], 40)
        self.assertIn("和", turn.facts)
        self.assertIn("40 个半回合", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["status"], "draw")
        self.assertEqual(view["outcome"], "draw")
        self.assertEqual(view["legal_moves"], [])
        self.assertEqual(view["no_progress"], 40)
        info = pvp_turn_state(room(), view)
        self.assertTrue(info["terminal"])
        self.assertIsNone(info["turn_seat"])
        self.assertIsNone(info["winner_seat"])
        self.assertEqual(info["outcome"], "draw")
        # A finished game ignores further moves.
        self.reject(data, self.payload((0, 7), (1, 6)), "已经结束")

    def test_draw_checked_at_exactly_forty_not_thirty_nine(self):
        data = self.pvp(F_DRAW, no_progress=39)
        self.assertEqual(data["status"], "playing")
        turn = self.play(data, (7, 0), (6, 1))
        self.assertTrue(turn.finished)
        self.assertEqual(data["outcome"], "draw")
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["no_progress"], 40)
        # 39 after a quiet move must still be playing.
        data = self.pvp(F_DRAW, no_progress=38)
        self.assertFalse(self.play(data, (7, 0), (6, 1)).finished)
        self.assertEqual(data["no_progress"], 39)
        self.assertEqual(data["status"], "playing")

    def test_quiet_promotion_resets_forty_move_counter(self):
        data = self.fresh(F_QUIET_PROMO, no_progress=39)
        turn = self.play(data, (1, 2), (0, 1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["no_progress"], 0)
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["next"], "ai")

    def test_capture_resets_forty_move_counter(self):
        data = self.fresh(F_CAPTURE, no_progress=39)
        turn = self.play(data, (5, 2), (3, 4))
        self.assertFalse(turn.finished)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["no_progress"], 0)
        self.assertEqual(data["move_count"], 1)

    def test_win_takes_precedence_over_draw_counter(self):
        # no_progress is already at 39; capturing the last black piece must win, not draw.
        data = self.fresh(F_RED_WIPES, no_progress=39)
        turn = self.play(data, (5, 2), (3, 4))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["end_reason"], "captured_all")
        self.assertEqual(data["no_progress"], 0)
        # Stalemating the opponent on the 40th half-move also wins (the opponent has no move).
        data = self.fresh(F_RED_STUCK, no_progress=39)
        turn = self.play(data, (3, 0), (2, 1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["end_reason"], "no_moves")


# ===========================================================================
# AI (async): legality, tactics, performance and strength
# ===========================================================================
class CheckersAITests(CheckersTestMixin, unittest.IsolatedAsyncioTestCase):
    def fast_game(self, depth=7, nodes=3500, seconds=5.0):
        game = CheckersGame()
        game.SEARCH_DEPTH = depth
        game.NODE_LIMIT = nodes
        game.TIME_LIMIT = seconds
        return game

    def default_game(self):
        return CheckersGame()

    async def play_ai_turn(self, game, data, rng, limit=16):
        """Call ai_turn until the AI's half-move is complete; return the Turns."""
        turns = []
        for _ in range(limit):
            before = copy.deepcopy(data)
            view_before = game.public(data)
            self.assertEqual(data["next"], "ai")
            self.assertTrue(view_before["legal_moves"])
            turn = await game.ai_turn(data, rng, None)
            turns.append(turn)
            self.assertIsInstance(turn, Turn)
            self.assertNotEqual(data, before, "ai_turn must always make a legal move")
            last = data["last_move"]
            if view_before["chain"]:
                hop_from = view_before["chain"]["at"]
            else:
                hop_from = last["from"]
            allowed = [(m["from"], m["to"]) for m in view_before["legal_moves"]]
            self.assertIn((hop_from, last["to"]), allowed, "ai_turn must play a legal move")
            self.assertEqual(last["path"][-1], last["to"])
            if data["next"] != "ai":
                break
            self.assertIsNotNone(data["chain"])
            self.assertEqual(data["chain"]["seat"], 1)
        return turns

    async def test_ai_makes_a_legal_move_and_returns_turn(self):
        game = self.fast_game()
        rng = random.Random(3)
        data = game.start({}, rng)
        self.play(data, (5, 2), (4, 3))
        self.assertEqual(data["next"], "ai")
        before_view = game.public(data)
        turns = await self.play_ai_turn(game, data, rng)
        self.assertTrue(turns)
        self.assertEqual(data["next"], "human")
        last = data["last_move"]
        self.assertEqual(last["seat"], 1)
        self.assertIn((tuple(last["from"]), tuple(last["to"])),
                      coords([(m["from"], m["to"]) for m in before_view["legal_moves"]]))
        self.assertFalse(turns[-1].finished)
        self.assertIn("我", turns[-1].facts)
        self.assertIn("轮到你了", turns[-1].facts)
        self.assertIsNone(data["chain"])
        self.assertEqual(data["move_count"], 2)
        total, captured = self.counts(data)
        self.assertEqual(total + captured, 24)

    async def test_ai_must_capture_when_available(self):
        game = self.fast_game()
        rng = random.Random(4)
        # Black has both quiet moves (0,7)->(1,6) and a mandatory capture (2,5)x(3,4)->(4,3).
        data = self.fresh(F_AI_CHAIN, next_turn="ai")
        self.assertEqual(self.legal_pairs(data), [((2, 5), (4, 3))])
        turns = await self.play_ai_turn(game, data, rng)
        self.assertTrue(turns)
        self.assertEqual(data["capture_count"], 2)
        self.assertEqual(data["last_move"]["from"], [2, 5])
        self.assertEqual(data["last_move"]["to"], [6, 1])
        self.assertEqual(data["last_move"]["captured"], [[3, 4], [5, 2]])
        self.assertIs(data["last_move"]["chain"], True)
        self.assertEqual(data["board"][6][1], BLACK_MAN)
        self.assertEqual(data["board"][0][7], BLACK_MAN, "the quiet alternative must not move")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["move_count"], 1)

        # A single-jump fixture: the AI still must capture (quiet (0,1)->(1,0) exists).
        data = self.fresh(F_BLACK_FORWARD, next_turn="ai")
        self.assertEqual(self.legal_pairs(data), [((2, 3), (4, 5))])
        view = self.game.public(data)
        self.assertTrue(all(m["capture"] for m in view["legal_moves"]))
        await self.play_ai_turn(game, data, rng)
        self.assertGreaterEqual(data["capture_count"], 1)
        self.assertEqual(data["last_move"]["from"], [2, 3])
        self.assertEqual(data["last_move"]["to"], [4, 5])

    async def test_ai_completes_chain_with_short_delay(self):
        game = self.fast_game()
        rng = random.Random(5)
        data = self.fresh(F_AI_CHAIN, next_turn="ai")
        # Before the first hop no chain exists yet: the normal thinking delay applies.
        self.assertEqual(game.ai_delay(data), game.AI_DELAY)
        self.assertLess(game.CHAIN_AI_DELAY, game.AI_DELAY)
        first = await game.ai_turn(data, rng, None)
        self.assertFalse(first.finished)
        self.assertEqual(data["next"], "ai", "the AI keeps the turn while its chain is active")
        self.assertEqual(data["chain"]["at"], [4, 3])
        self.assertEqual(data["capture_count"], 1)
        self.assertEqual(data["move_count"], 0)
        self.assertEqual(data["last_move"]["path"], [[2, 5], [4, 3]])
        self.assertIs(data["last_move"]["chain"], True)
        self.assertIsNotNone(game.ai_delay(data))
        self.assertEqual(game.ai_delay(data), game.CHAIN_AI_DELAY)
        self.assertLessEqual(game.ai_delay(data), 0.3)
        second = await game.ai_turn(data, rng, None)
        self.assertFalse(second.finished)
        self.assertEqual(data["next"], "human")
        self.assertIsNone(data["chain"])
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["capture_count"], 2)
        self.assertEqual(data["last_move"]["path"], [[2, 5], [4, 3], [6, 1]])
        self.assertEqual(data["recent_moves"], [data["last_move"]])
        self.assertIn("连跳完成", second.facts)
        self.assertIn("轮到你了", second.facts)
        self.assertIsNone(game.ai_delay(data))

    async def test_ai_plays_a_winning_capture(self):
        game = self.fast_game()
        data = self.fresh(F_BLACK_WIPES, next_turn="ai")
        turn = await game.ai_turn(data, random.Random(6), None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertIs(data["finished"], True)
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["end_reason"], "captured_all")
        self.assertEqual(data["board"][4][3], BLACK_MAN)
        self.assertIn("我赢下这局", turn.facts)
        self.assertEqual(data["capture_count"], 1)
        self.assertIn("棋子已经被吃光", turn.facts)

    async def test_ai_prefers_the_longer_capture_chain(self):
        game = self.fast_game()
        data = self.fresh(F_AI_CHOICE, next_turn="ai")
        options = self.legal_pairs(data)
        self.assertIn(((2, 1), (4, 3)), options)
        self.assertIn(((0, 7), (2, 5)), options)
        turn = await self.play_ai_turn(game, data, random.Random(7))
        self.assertTrue(turn)
        self.assertEqual(data["last_move"]["from"], [2, 1], "the 2-piece chain must beat the 1-piece jump")
        self.assertEqual(data["last_move"]["path"], [[2, 1], [4, 3], [6, 5]])
        self.assertEqual(data["capture_count"], 2)
        self.assertEqual(data["board"][6][5], BLACK_MAN)
        self.assertEqual(data["board"][0][7], BLACK_MAN)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["move_count"], 1)

    async def test_ai_avoids_hanging_a_piece(self):
        game = self.fast_game()
        data = self.fresh(F_AI_HANG, next_turn="ai")
        self.assertEqual(coords([(m["from"], m["to"]) for m in game.public(data)["legal_moves"]]),
                         [((4, 3), (5, 2)), ((4, 3), (5, 4))])
        turn = await game.ai_turn(data, random.Random(8), None)
        self.assertFalse(turn.finished)
        self.assertEqual(data["last_move"]["to"], [5, 2],
                         "moving to (5,4) would be captured by (6,5); the AI must see it")
        self.assertEqual(data["board"][5][2], BLACK_MAN)
        self.assertEqual(data["board"][5][4], EMPTY)
        self.assertEqual(data["next"], "human")
        self.assertIn(((6, 5), (5, 4)), self.legal_pairs(data))
        self.assertFalse(any(m["capture"] for m in game.public(data)["legal_moves"]))

    async def test_ai_without_legal_moves_loses(self):
        game = self.fast_game()
        data = self.fresh(F_BLACK_STUCK, next_turn="ai")
        self.assertEqual(game.public(data)["legal_moves"], [])
        turn = await game.ai_turn(data, random.Random(9), None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["outcome"], "user_won")
        self.assertIs(data["finished"], True)
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["end_reason"], "no_moves")
        self.assertIn("没有合法着法", turn.facts)
        self.assertIn("你赢下这局", turn.facts)

    async def test_ai_turn_is_a_safe_noop_when_not_its_turn(self):
        game = self.fast_game()
        data = game.start({}, random.Random(1))
        before = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), None)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("轮到你了", turn.facts)
        # Finished game: no move.
        data = self.fresh(F_RED_WIPES)
        self.play(data, (5, 2), (3, 4))
        before = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), None)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("已经结束", turn.facts)
        # PvP: never auto-moves, even when next == "ai".
        data = self.pvp(F_AI_CHAIN, next_turn="ai")
        before = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), None)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("双人", turn.facts)

    async def test_ai_random_playout_is_always_legal(self):
        for seed in (11, 23):
            with self.subTest(seed=seed):
                game = self.fast_game(nodes=2500, depth=6)
                rng = random.Random(seed)
                data = game.start({}, rng)
                guard = 0
                while data["status"] == "playing" and guard < 400:
                    guard += 1
                    if data["next"] == "human":
                        legal = game.public(data)["legal_moves"]
                        self.assertTrue(legal)
                        move = rng.choice(legal)
                        game.advance(data, {"from": move["from"], "to": move["to"]}, rng)
                    else:
                        view_before = game.public(data)
                        turn = await game.ai_turn(data, rng, None)
                        self.assertIsInstance(turn.facts, str)
                        last = data["last_move"]
                        hop_from = view_before["chain"]["at"] if view_before["chain"] else last["from"]
                        allowed = [(m["from"], m["to"]) for m in view_before["legal_moves"]]
                        self.assertIn((hop_from, last["to"]), allowed)
                        self.assertEqual(last["path"][-1], last["to"])
                    view = game.public(data)
                    total = view["pieces"]["red"]["total"] + view["pieces"]["black"]["total"]
                    self.assertEqual(total + view["capture_count"], 24)
                    self.assertLessEqual(len(view["recent_moves"]), RECENT_LIMIT)
                    self.assertEqual(view["move_count"], len(data["recent_moves"]) if data["move_count"] <= RECENT_LIMIT else data["move_count"])
                    if data.get("chain"):
                        self.assertEqual(data["next"], "ai")
                        self.assertEqual(game.ai_delay(data), game.CHAIN_AI_DELAY)
                self.assertNotEqual(data["status"], "playing", "the playout must terminate")
                self.assertTrue(data["finished"])
                self.assertEqual(data["next"], "finished")
                self.assertIn(data["outcome"], ("user_won", "bot_won", "draw"))
                total, captured = self.counts(data)
                self.assertEqual(total + captured, 24)

    async def test_ai_beats_random_as_black(self):
        wins = 0
        outcomes = []
        for seed in (3000, 3001, 3002, 3003):
            game = self.fast_game(nodes=3500, depth=7, seconds=5.0)
            rng = random.Random(seed)
            data = game.start({}, rng)
            guard = 0
            while data["status"] == "playing" and guard < 400:
                guard += 1
                if data["next"] == "human":
                    legal = game.public(data)["legal_moves"]
                    self.assertTrue(legal)
                    move = rng.choice(legal)
                    game.advance(data, {"from": move["from"], "to": move["to"]}, rng)
                else:
                    await game.ai_turn(data, rng, None)
            self.assertNotEqual(data["status"], "playing")
            outcomes.append(data["outcome"])
            wins += 1 if data["outcome"] == "bot_won" else 0
        self.assertGreaterEqual(wins, 3, f"AI as black should beat a random player; outcomes={outcomes}")

    def test_engine_beats_random_as_red_and_black(self):
        """Drive the pure engine through PvP states for both colours."""
        for engine_side, win_outcome, seeds in (
            (RED, "user_won", (2000, 2001, 2002, 2003)),
            (BLACK, "bot_won", (2004, 2005, 2006, 2007)),
        ):
            wins = 0
            outcomes = []
            for seed in seeds:
                rng = random.Random(seed)
                game = CheckersGame()
                data = game.start({"pvp": True, "seat_names": ["A", "B"]}, rng)
                guard = 0
                while data["status"] == "playing" and guard < 400:
                    guard += 1
                    side = RED if data["next"] == "human" else BLACK
                    if side == engine_side:
                        chain = data.get("chain")
                        at = chain["at"] if chain else None
                        picked = _choose_first_step(
                            [row[:] for row in data["board"]], side, at, rng,
                            7, 3500, 5.0)
                        self.assertIsNotNone(picked)
                        model = [s for s in game.legal_steps(data["board"], side, chain)
                                 if s["from"] == list(picked[0]) and s["to"] == list(picked[1])]
                        self.assertTrue(model, "engine picked an illegal step")
                        payload = {"from": list(picked[0]), "to": list(picked[1])}
                    else:
                        legal = game.public(data)["legal_moves"]
                        move = rng.choice(legal)
                        payload = {"from": move["from"], "to": move["to"]}
                    game.advance(data, payload, rng)
                self.assertNotEqual(data["status"], "playing")
                outcomes.append(data["outcome"])
                wins += 1 if data["outcome"] == win_outcome else 0
            self.assertGreaterEqual(wins, 3, f"engine as {'red' if engine_side == RED else 'black'} "
                                             f"should beat random; outcomes={outcomes}")

    def test_search_cross_checks_board_rules(self):
        """Bitboard turn generation must agree with the list-based legal steps."""
        rng = random.Random(4242)
        checked = 0
        for _ in range(3):
            game = CheckersGame()
            data = game.start({"pvp": True, "seat_names": ["A", "B"]}, rng)
            for _ in range(70):
                if data["status"] != "playing":
                    break
                side = RED if data["next"] == "human" else BLACK
                chain = data.get("chain")
                steps = _legal_steps(data["board"], side, chain)
                red, red_k, black, black_k = _to_bits(data["board"])
                turns = _gen_turns(red, red_k, black, black_k, side)
                if chain is not None:
                    chain_sq = chain["at"][0] * 4 + chain["at"][1] // 2
                    turns = [t for t in turns if t[0] == chain_sq]
                self.assertTrue(steps, "playing states always have a legal step")
                self.assertTrue(turns)
                bb_pairs = {(t[0], t[4]) for t in turns}
                board_pairs = {(s["from"][0] * 4 + s["from"][1] // 2,
                                s["to"][0] * 4 + s["to"][1] // 2) for s in steps}
                self.assertEqual(bb_pairs, board_pairs)
                # Every complete turn starts with one of the legal steps.
                for move in turns:
                    first = (move[4] >> 2, 2 * (move[4] % 4) + (1 if (move[4] >> 2) % 2 == 0 else 0))
                    self.assertIn((move[0] >> 2, 2 * (move[0] % 4) + (1 if (move[0] >> 2) % 2 == 0 else 0)),
                                  [tuple(s["from"]) for s in steps])
                    self.assertIn(first, [tuple(s["to"]) for s in steps])
                checked += 1
                choice = rng.choice(steps)
                game.advance(data, {"from": choice["from"], "to": choice["to"]}, rng)
        self.assertGreater(checked, 60)

    def test_gen_turns_matches_manual_chain_and_promotion(self):
        red, red_k, black, black_k = _to_bits(F_PROMO_CHAIN)
        turns = _gen_turns(red, red_k, black, black_k, RED)
        self.assertEqual(len(turns), 1)
        frm, to, captured, promoted, first_to = turns[0]
        self.assertEqual((_sq_to_rc(frm), _sq_to_rc(first_to), _sq_to_rc(to), promoted),
                         ((4, 3), (2, 5), (0, 3), True))
        self.assertEqual(captured.bit_count(), 2)

    def test_search_respects_node_budget_and_tie_breaking(self):
        data = self.game.start({}, random.Random(0))
        self.play(data, (5, 2), (4, 3))
        picked = _choose_first_step([row[:] for row in data["board"]], BLACK, None,
                                    random.Random(1), 11, 300, 5.0)
        self.assertIsNotNone(picked)
        self.assertGreater(picked[3], 0)
        self.assertLessEqual(picked[3], 300)
        allowed = [(tuple(s["from"]), tuple(s["to"])) for s in self.game.legal_steps(data["board"], BLACK)]
        self.assertIn((tuple(picked[0]), tuple(picked[1])), allowed)
        # Equal scores are broken by the rng, not always by list order.
        board = self.game.start({}, random.Random(0))["board"]
        seen = set()
        with mock.patch.object(checkers_module, "_eval_bits", lambda *args: 0):
            for seed in range(16):
                chosen = _choose_first_step([row[:] for row in board], RED, None,
                                            random.Random(seed), 1, 50000, 5.0)
                self.assertIsNotNone(chosen)
                seen.add((tuple(chosen[0]), tuple(chosen[1])))
        self.assertGreaterEqual(len(seen), 2, "equal root scores should be shuffled by rng")

    def test_search_is_deterministic_for_the_same_seed(self):
        board = self.game.start({}, random.Random(0))["board"]
        first = _choose_first_step([row[:] for row in board], RED, None, random.Random(5),
                                   4, 200000, 5.0)
        second = _choose_first_step([row[:] for row in board], RED, None, random.Random(5),
                                    4, 200000, 5.0)
        self.assertIsNotNone(first)
        self.assertEqual(first, second)

    async def test_ai_turn_does_not_block_the_event_loop(self):
        game = self.fast_game(depth=11, nodes=30000, seconds=0.3)
        rng = random.Random(3)
        data = game.start({}, rng)
        self.play(data, (5, 2), (4, 3))
        task = asyncio.create_task(game.ai_turn(data, rng, None))
        ticks = 0
        while not task.done():
            await asyncio.sleep(0.01)
            ticks += 1
        turn = await task
        self.assertGreaterEqual(ticks, 3, "ai_turn must run off the event loop")
        self.assertIsInstance(turn.facts, str)
        self.assertGreater(data["move_count"], 1)

    def test_default_budget_reply_is_fast_and_legal(self):
        game = CheckersGame()
        rng = random.Random(77)
        data = game.start({}, rng)
        # Build a real midgame quickly with a smaller budget, then restore defaults.
        game.SEARCH_DEPTH, game.NODE_LIMIT, game.TIME_LIMIT = 6, 1500, 2.0
        guard = 0
        while data["status"] == "playing" and data["move_count"] < 10 and guard < 80:
            guard += 1
            if data["next"] == "human":
                move = rng.choice(game.legal_steps(data["board"], RED))
                game.advance(data, {"from": move["from"], "to": move["to"]}, rng)
            else:
                asyncio.run(game.ai_turn(data, rng, None))
        if data["status"] == "playing" and data["next"] == "human":
            move = rng.choice(game.legal_steps(data["board"], RED))
            game.advance(data, {"from": move["from"], "to": move["to"]}, rng)
        if data["status"] != "playing" or data["next"] != "ai":
            game = CheckersGame()
            rng = random.Random(77)
            data = game.start({}, rng)
            game.advance(data, {"from": [5, 2], "to": [4, 3]}, rng)
        game.SEARCH_DEPTH = CheckersGame.SEARCH_DEPTH
        game.NODE_LIMIT = CheckersGame.NODE_LIMIT
        game.TIME_LIMIT = CheckersGame.TIME_LIMIT
        view_before = game.public(data)
        self.assertEqual(view_before["next"], "ai")
        started = time.perf_counter()
        turn = asyncio.run(game.ai_turn(data, rng, None))
        elapsed = time.perf_counter() - started
        self.assertIsInstance(turn.facts, str)
        self.assertGreater(len(turn.facts), 5)
        self.assertLess(elapsed, 2.0, f"default AI reply took {elapsed:.2f}s")
        self.assertGreater(elapsed, 0.01)
        last = data["last_move"]
        hop_from = view_before["chain"]["at"] if view_before["chain"] else last["from"]
        self.assertIn((hop_from, last["to"]),
                      [(m["from"], m["to"]) for m in view_before["legal_moves"]])
        total, captured = self.counts(data)
        self.assertEqual(total + captured, 24)


# ===========================================================================
# PvP (seat 0 = red / "human", seat 1 = black / "ai") and restart
# ===========================================================================
class CheckersPvpTests(CheckersTestMixin, unittest.TestCase):
    def test_pvp_start_and_public_projection(self):
        data = self.pvp()
        view = self.game.public(data)
        self.assertEqual(set(view), PVP_PUBLIC_KEYS)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], list(NAMES))
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["outcome"], "")
        self.assertIs(view["finished"], False)
        self.assertEqual(view["move_count"], 0)
        self.assertEqual(view["legal_moves"][0]["seat"], 0)
        self.assertGreater(len(view["legal_moves"]), 0)
        self.assertEqual(self.game.public(data, "ai"), view)
        self.assertEqual(self.game.public(data, "spectator"), view)
        self.assertTrue(self.game.opening(data).generated)
        names = self.game.public(data)["seat_names"]
        self.assertNotIn("你", names)
        # solo start stays free of pvp markers
        solo = self.game.start({}, random.Random(1))
        self.assertNotIn("pvp", self.game.public(solo))
        self.assertNotIn("seat_names", self.game.public(solo))

    def test_pvp_turn_state_alternates_between_seats(self):
        data = self.pvp()
        view = self.game.public(data)
        info = pvp_turn_state(room(), view)
        self.assertEqual(info, {"outcome": "", "terminal": False, "turn_seat": 0, "winner_seat": None})
        # seat 0 (red / human) opens
        self.play(data, (5, 2), (4, 3))
        view = self.game.public(data)
        self.assertEqual(view["next"], "ai")
        info = pvp_turn_state(room(), view)
        self.assertEqual((info["turn_seat"], info["terminal"]), (1, False))
        black_moves = coords([(m["from"], m["to"]) for m in view["legal_moves"]])
        self.assertIn(((2, 3), (3, 4)), black_moves)
        self.assertIn(((2, 3), (3, 2)), black_moves)
        self.assertTrue(all(m["seat"] == 1 for m in view["legal_moves"]))
        # a paused table never hands out a turn seat
        paused = pvp_turn_state(room(phase="paused"), view)
        self.assertIsNone(paused["turn_seat"])
        self.assertFalse(paused["terminal"])
        # seat 1 (black / ai) replies
        self.play(data, (2, 3), (3, 4))
        self.assertEqual(data["next"], "human")
        self.assertEqual(pvp_turn_state(room(), self.game.public(data))["turn_seat"], 0)
        self.assertEqual(data["move_count"], 2)
        self.assertIsNone(self.game.ai_delay(data))

    def test_pvp_red_double_jump_keeps_the_same_seat(self):
        data = self.pvp(F_DOUBLE)
        self.play(data, (5, 2), (3, 4))
        self.assertEqual(data["next"], "human")
        view = self.game.public(data)
        info = pvp_turn_state(room(), view)
        self.assertEqual((info["turn_seat"], info["terminal"]), (0, False))
        self.assertEqual(view["chain"]["seat"], 0)
        self.assertEqual(self.legal_pairs(data), [((3, 4), (1, 6))])
        # The black seat may not jump in while red is mid-chain.
        before = copy.deepcopy(data)
        turn = self.game.advance(data, self.payload((0, 1), (1, 2)), random.Random(3))
        self.assertEqual(data, before)
        self.assertIn("现在轮到红方走子", turn.facts)
        self.assertIsNone(self.game.ai_delay(data))
        # Red finishes the chain; the shell now hands the turn to the black seat.
        turn = self.play(data, (3, 4), (1, 6))
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "ai")
        view = self.game.public(data)
        self.assertEqual(pvp_turn_state(room(), view)["turn_seat"], 1)
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["capture_count"], 2)
        self.assertIn("轮到阿黑", turn.facts)
        self.assertNotIn("你", turn.facts)

    def test_pvp_black_double_jump_keeps_the_second_seat(self):
        data = self.pvp(F_AI_CHAIN, next_turn="ai")
        self.assertEqual(pvp_turn_state(room(), self.game.public(data))["turn_seat"], 1)
        turn = self.play(data, (2, 5), (4, 3))
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["chain"]["seat"], 1)
        self.assertEqual(data["chain"]["at"], [4, 3])
        self.assertEqual(pvp_turn_state(room(), self.game.public(data))["turn_seat"], 1)
        self.assertEqual(self.legal_pairs(data), [((4, 3), (6, 1))])
        # The red seat cannot move while black is mid-chain.
        before = copy.deepcopy(data)
        reject = self.game.advance(data, self.payload((7, 6), (6, 5)), random.Random(3))
        self.assertEqual(data, before)
        self.assertIn("现在轮到黑方走子", reject.facts)
        turn = self.play(data, (4, 3), (6, 1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["capture_count"], 2)
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(pvp_turn_state(room(), self.game.public(data))["turn_seat"], 0)
        self.assertIn("阿黑", turn.facts)
        self.assertIn("轮到阿红", turn.facts)
        self.assertIn("连跳完成", turn.facts)

    def test_pvp_red_win_is_user_won(self):
        data = self.pvp(F_RED_WIPES)
        turn = self.play(data, (5, 2), (3, 4))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["outcome"], "user_won")
        self.assertEqual(data["next"], "finished")
        view = self.game.public(data)
        info = pvp_turn_state(room(), view)
        self.assertTrue(info["terminal"])
        self.assertEqual(info["outcome"], "user_won")
        self.assertEqual(info["winner_seat"], 0)
        self.assertIsNone(info["turn_seat"])
        self.assertEqual(info["winner_seat"], 0)
        for phrase in (NAMES[0], "红方", "赢下这局", "再来一局"):
            self.assertIn(phrase, turn.facts)
        self.assertNotIn("你赢下", turn.facts)
        self.assertNotIn("我赢下", turn.facts)

    def test_pvp_black_win_is_bot_won(self):
        data = self.pvp(F_BLACK_WIPES, next_turn="ai")
        turn = self.play(data, (2, 5), (4, 3))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertEqual(data["next"], "finished")
        info = pvp_turn_state(room(), self.game.public(data))
        self.assertTrue(info["terminal"])
        self.assertEqual(info["outcome"], "bot_won")
        self.assertEqual(info["winner_seat"], 1)
        self.assertIsNone(info["turn_seat"])
        for phrase in (NAMES[1], "黑方", "赢下这局"):
            self.assertIn(phrase, turn.facts)
        self.assertNotIn("你赢下", turn.facts)

    def test_pvp_stalemate_win_counts_for_the_mover(self):
        data = self.pvp(F_RED_STUCK)
        turn = self.play(data, (3, 0), (2, 1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["end_reason"], "no_moves")
        info = pvp_turn_state(room(), self.game.public(data))
        self.assertEqual((info["terminal"], info["winner_seat"]), (True, 0))
        # Black stalemates red: bot_won from seat 0's perspective.
        board = sparse(("R", 7, 6), ("b", 6, 5), ("b", 6, 7), ("b", 5, 4), ("b", 4, 7))
        data = self.pvp(board, next_turn="ai")
        # Black moves (4,7)->(5,6) and leaves the red king at (7,6) with no move.
        turn = self.play(data, (4, 7), (5, 6))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["end_reason"], "no_moves")
        info = pvp_turn_state(room(), self.game.public(data))
        self.assertEqual((info["terminal"], info["winner_seat"]), (True, 1))

    def test_pvp_draw_and_terminal_contract(self):
        data = self.pvp(F_DRAW, no_progress=39)
        turn = self.play(data, (7, 0), (6, 1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertEqual(data["outcome"], "draw")
        self.assertEqual(data["next"], "finished")
        info = pvp_turn_state(room(), self.game.public(data))
        self.assertTrue(info["terminal"])
        self.assertIsNone(info["winner_seat"])
        self.assertIsNone(info["turn_seat"])
        self.assertEqual(info["outcome"], "draw")
        # pvp_turn_state also treats next="finished" as terminal on its own.
        synthetic = {"next": "finished", "status": "playing", "outcome": ""}
        self.assertTrue(pvp_turn_state(room(), synthetic)["terminal"])
        self.assertIsNone(pvp_turn_state(room(), synthetic)["turn_seat"])

    def test_pvp_ai_delay_always_none_and_ai_turn_is_noop(self):
        data = self.pvp()
        self.assertIsNone(self.game.ai_delay(data))
        self.play(data, (5, 2), (4, 3))
        self.assertEqual(data["next"], "ai")
        self.assertIsNone(self.game.ai_delay(data), "PvP must never schedule a local AI move")
        before = copy.deepcopy(data)
        turn = asyncio.run(self.game.ai_turn(data, random.Random(1), None))
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("双人", turn.facts)
        # even a chain on black's seat has no AI delay in PvP
        data = self.pvp(F_AI_CHAIN, next_turn="ai")
        self.play(data, (2, 5), (4, 3))
        self.assertEqual(data["chain"]["seat"], 1)
        self.assertIsNone(self.game.ai_delay(data))

    def test_pvp_hint_for_each_seat_is_legal_and_readonly(self):
        data = self.pvp(F_CAPTURE)
        before = copy.deepcopy(data)
        hint = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("提示：", hint.facts)
        self.assertIn("阿红", hint.facts)
        for phrase in ("第 6 行第 3 列", "第 4 行第 5 列", "吃掉黑兵"):
            self.assertIn(phrase, hint.facts)
        # After red moves, it is the black seat's turn and the hint is for black.
        self.play(data, (5, 2), (3, 4))
        before = copy.deepcopy(data)
        hint = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("阿黑", hint.facts)
        self.assertRegex(hint.facts, CELL_RE)
        moves = self.game.public(data)["legal_moves"]
        described = [(m["from"], m["to"]) for m in moves
                     if f"第 {m['from'][0] + 1} 行第 {m['from'][1] + 1} 列" in hint.facts
                     and f"第 {m['to'][0] + 1} 行第 {m['to'][1] + 1} 列" in hint.facts]
        self.assertTrue(described, "PvP hint must describe one of the current legal moves")
        for phrase in ("伙伴", "我"):
            self.assertNotIn(phrase, hint.facts)

    def test_restart_preserves_pvp_and_both_seat_names(self):
        old = self.pvp()
        self.play(old, (5, 2), (4, 3))
        old["no_progress"] = 7
        previous = self.game.public(old)
        rng = random.Random(5)
        fresh = self.game.restart({}, rng, previous)
        self.assertIs(fresh["pvp"], True)
        self.assertEqual(fresh["seat_names"], list(NAMES))
        self.assertEqual(fresh["next"], "human")
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(fresh["move_count"], 0)
        self.assertEqual(fresh["capture_count"], 0)
        self.assertEqual(fresh["no_progress"], 0)
        self.assertIsNone(fresh["last_move"])
        self.assertEqual(fresh["recent_moves"], [])
        self.assertIsNone(fresh["chain"])
        self.assertEqual(fresh["board"], self.game.start({}, rng)["board"])
        self.assertIsNot(fresh["board"], old["board"])
        self.assertEqual(self.game.public(fresh)["next"], "human")
        self.assertEqual(self.game.public(fresh)["outcome"], "")
        # A new PvP config can rename the seats for the rematch.
        renamed = self.game.restart({"pvp": True, "seat_names": ["丙", "丁"]}, rng, previous)
        self.assertIs(renamed["pvp"], True)
        self.assertEqual(renamed["seat_names"], ["丙", "丁"])
        # A pvp config without names inherits the previous names.
        inherited = self.game.restart({"pvp": True}, rng, previous)
        self.assertIs(inherited["pvp"], True)
        self.assertEqual(inherited["seat_names"], list(NAMES))
        # A solo restart must never inherit PvP metadata from a previous solo view.
        solo_old = self.game.start({}, rng)
        solo_previous = self.game.public(solo_old)
        solo_fresh = self.game.restart({}, rng, solo_previous)
        self.assertNotIn("pvp", solo_fresh)
        self.assertNotIn("seat_names", solo_fresh)
        self.assertNotIn("pvp", self.game.public(solo_fresh))
        # But a PvP previous view with a plain config keeps the table (restart contract).
        kept = self.game.restart({}, rng, previous)
        self.assertIs(kept["pvp"], True)
        self.assertEqual(kept["seat_names"], list(NAMES))
        # Restarted states are playable: red can move immediately.
        turn = self.play(fresh, (5, 2), (4, 3))
        self.assertFalse(turn.finished)
        self.assertEqual(fresh["next"], "ai")
        self.assertEqual(self.game.public(fresh)["move_count"], 1)


# ===========================================================================
# Concessions, hints, scene details and describe_action
# ===========================================================================
class CheckersConcedeHintSceneTests(CheckersTestMixin, unittest.TestCase):
    def test_solo_concede_counts_as_a_loss(self):
        data = self.fresh(F_CAPTURE, move_count=3, capture_count=1, no_progress=2)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertIs(data["finished"], True)
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["end_reason"], "resigned")
        self.assertIsNone(data["chain"])
        self.assertEqual(data["move_count"], 3)
        self.assertEqual(data["capture_count"], 1)
        self.assertIn("认输", turn.facts)
        self.assertIn("再来一局", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["outcome"], "bot_won")
        self.assertIs(view["finished"], True)
        self.assertEqual(view["legal_moves"], [])
        self.assertIsNone(self.game.ai_delay(data))
        # A second concession never changes the recorded result.
        snapshot = copy.deepcopy(data)
        again = self.game.concede(data)
        self.assertEqual(data, snapshot)
        self.assertTrue(again.finished)
        self.assertEqual(again.outcome, "bot_won")

    def test_solo_concede_after_a_win_or_draw_does_not_rewrite_it(self):
        data = self.fresh(F_RED_WIPES)
        self.play(data, (5, 2), (3, 4))
        self.assertEqual(data["outcome"], "user_won")
        snapshot = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertEqual(data, snapshot)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["outcome"], "user_won")

        draw = self.pvp(F_DRAW, no_progress=39)
        self.play(draw, (7, 0), (6, 1))
        self.assertEqual(draw["outcome"], "draw")
        snapshot = copy.deepcopy(draw)
        turn = self.game.concede(draw)
        self.assertEqual(draw, snapshot)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")

    def test_party_style_state_concede_and_ai_still_responds(self):
        # Party rooms have no pvp marker: every member plays red, and the AI answers.
        data = self.game.start({}, random.Random(1))
        self.assertNotIn("pvp", self.game.public(data))
        self.play(data, (5, 2), (4, 3))
        self.assertEqual(data["next"], "ai")
        delay = self.game.ai_delay(data)
        self.assertIsNotNone(delay)
        self.assertGreaterEqual(delay, 0.3)
        self.assertLessEqual(delay, 0.55)
        self.assertEqual(delay, self.game.AI_DELAY)
        turn = asyncio.run(self.game.ai_turn(data, random.Random(2), None))
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["move_count"], 2)
        # Another party member continues on the shared red side.
        legal = self.game.public(data)["legal_moves"]
        move = legal[0]
        turn = self.game.advance(data, {"from": move["from"], "to": move["to"]}, random.Random(3))
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "ai")
        # Any member's concede counts as the team's loss.
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertEqual(data["next"], "finished")
        self.assertNotIn("pvp", self.game.public(data))

    def test_pvp_concede_semantics_follow_the_seat_to_move(self):
        # Seat 0 (red) to move resigns -> seat 1 (black) wins -> bot_won.
        data = self.pvp()
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["end_reason"], "resigned")
        self.assertIs(data["finished"], True)
        for phrase in (NAMES[0], "认输", NAMES[1], "黑方", "拿下", "再来一局"):
            self.assertIn(phrase, turn.facts)
        info = pvp_turn_state(room(), self.game.public(data))
        self.assertEqual((info["terminal"], info["winner_seat"], info["outcome"]), (True, 1, "bot_won"))
        snapshot = copy.deepcopy(data)
        again = self.game.concede(data)
        self.assertEqual(data, snapshot)
        self.assertTrue(again.finished)
        self.assertEqual(again.outcome, "bot_won")
        self.assertIn("已经结束", again.facts)

        # Seat 1 (black) to move resigns -> seat 0 (red) wins -> user_won.
        data = self.pvp()
        self.play(data, (5, 2), (4, 3))
        self.assertEqual(data["next"], "ai")
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["outcome"], "user_won")
        self.assertEqual(data["next"], "finished")
        for phrase in (NAMES[1], "认输", NAMES[0], "红方", "拿下"):
            self.assertIn(phrase, turn.facts)
        info = pvp_turn_state(room(), self.game.public(data))
        self.assertEqual((info["terminal"], info["winner_seat"], info["outcome"]), (True, 0, "user_won"))

    def test_pvp_concede_during_a_chain_belongs_to_the_chaining_seat(self):
        data = self.pvp(F_DOUBLE)
        self.play(data, (5, 2), (3, 4))
        self.assertEqual(data["next"], "human")
        self.assertIsNotNone(data["chain"])
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertEqual(data["next"], "finished")
        self.assertIsNone(data["chain"])
        self.assertIn("认输", turn.facts)
        # Black seat mid-chain: its own resignation hands the win to red.
        data = self.pvp(F_AI_CHAIN, next_turn="ai")
        self.play(data, (2, 5), (4, 3))
        self.assertEqual(data["chain"]["seat"], 1)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["outcome"], "user_won")

    def test_hint_solo_initial_and_capture_positions(self):
        data = self.game.start({}, random.Random(1))
        before = copy.deepcopy(data)
        hint = self.game.hint(data)
        self.assertEqual(data, before, "hint must never modify the state")
        self.assertIsInstance(hint, Turn)
        self.assertFalse(hint.finished)
        self.assertTrue(hint.facts.startswith("提示："))
        self.assertRegex(hint.facts, CELL_RE)
        matches = [m for m in self.game.public(data)["legal_moves"]
                   if f"第 {m['from'][0] + 1} 行第 {m['from'][1] + 1} 列" in hint.facts
                   and f"第 {m['to'][0] + 1} 行第 {m['to'][1] + 1} 列" in hint.facts]
        self.assertTrue(matches, "hint must give coordinates of a legal step")
        for phrase in ("伙伴", "AI"):
            self.assertNotIn(phrase, hint.facts)

        data = self.fresh(F_CAPTURE)
        before = copy.deepcopy(data)
        hint = self.game.hint(data)
        self.assertEqual(data, before)
        for phrase in ("第 6 行第 3 列", "第 4 行第 5 列", "吃掉黑兵", "红兵"):
            self.assertIn(phrase, hint.facts)
        self.assertNotIn("走到", hint.facts)

    def test_hint_during_chain_points_to_the_forced_continuation(self):
        data = self.fresh(F_DOUBLE)
        self.play(data, (5, 2), (3, 4))
        before = copy.deepcopy(data)
        hint = self.game.hint(data)
        self.assertEqual(data, before)
        for phrase in ("还要继续跳", "第 4 行第 5 列", "第 2 行第 7 列", "黑兵"):
            self.assertIn(phrase, hint.facts)
        # Finishing the chain completes the turn.
        self.play(data, (3, 4), (1, 6))
        self.assertEqual(data["next"], "ai")

    def test_hint_on_ai_turn_and_finished_games(self):
        data = self.game.start({}, random.Random(1))
        self.play(data, (5, 2), (4, 3))
        before = copy.deepcopy(data)
        hint = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("再给你提示", hint.facts)
        self.assertFalse(hint.finished)
        # finished game
        data = self.fresh(F_RED_WIPES)
        self.play(data, (5, 2), (3, 4))
        before = copy.deepcopy(data)
        hint = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("已经结束", hint.facts)
        # broken state
        broken = self.game.hint(None)
        self.assertIn("存档", broken.facts)

    def test_scene_details_solo(self):
        data = self.game.start({}, random.Random(1))
        view = self.game.public(data)
        details = self.game.scene_details(view)
        self.assertIsInstance(details, dict)
        self.assertEqual(details["move_count"], 0)
        self.assertEqual(details["next"], "human")
        self.assertEqual(details["status"], "playing")
        self.assertEqual(details["outcome"], "")
        self.assertEqual(details["pieces"]["red"], {"men": 12, "kings": 0, "total": 12})
        self.assertEqual(details["recent_moves"], [])
        self.assertNotIn("pvp", details)
        self.assertNotIn("seat_names", details)
        for phrase in ("西洋跳棋", "共 0 步", "轮到用户（红方）", "红方剩 12 子（0 王）",
                       "黑方剩 12 子（0 王）", "连续 0 个半回合"):
            self.assertIn(phrase, details["summary"])

        self.play(data, (5, 2), (4, 3))
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["move_count"], 1)
        self.assertEqual(details["next"], "ai")
        self.assertEqual(details["pieces"]["red"]["total"], 12)
        self.assertEqual(len(details["recent_moves"]), 1)
        recent = details["recent_moves"][0]
        self.assertEqual(recent["seat"], 0)
        self.assertEqual(recent["side"], "红方")
        self.assertEqual(recent["from"], "第 6 行第 3 列")
        self.assertEqual(recent["to"], "第 5 行第 4 列")
        self.assertEqual(recent["captured"], 0)
        self.assertIs(recent["promoted"], False)
        self.assertEqual(details["last_move"], recent)
        for phrase in ("轮到AI伙伴（黑方）", "最近一手：红方 第 6 行第 3 列 → 第 5 行第 4 列"):
            self.assertIn(phrase, details["summary"])

        # capture + result summary
        cap = self.fresh(F_CAPTURE)
        self.play(cap, (5, 2), (3, 4))
        details = self.game.scene_details(self.game.public(cap))
        self.assertEqual(details["recent_moves"][0]["captured"], 1)
        self.assertIn("吃 1 子", details["last_move"]["label"])
        self.assertEqual(details["pieces"]["black"]["total"], 1)

        win = self.fresh(F_RED_WIPES)
        self.play(win, (5, 2), (3, 4))
        details = self.game.scene_details(self.game.public(win))
        self.assertEqual(details["status"], "user_won")
        self.assertEqual(details["outcome"], "user_won")
        self.assertEqual(details["next"], "finished")
        for phrase in ("用户（红方）赢下这局", "对方棋子已被吃光"):
            self.assertIn(phrase, details["summary"])

        lose = self.fresh(F_BLACK_WIPES, next_turn="ai")
        asyncio.run(self.game.ai_turn(lose, random.Random(1), None))
        details = self.game.scene_details(self.game.public(lose))
        self.assertEqual(details["status"], "bot_won")
        self.assertIn("AI伙伴（黑方）赢下这局", details["summary"])

        draw = self.fresh(F_DRAW, no_progress=39)
        self.play(draw, (7, 0), (6, 1))
        details = self.game.scene_details(self.game.public(draw))
        self.assertEqual(details["status"], "draw")
        self.assertIn("双方和棋", details["summary"])
        self.assertIn("连续 40 个半回合无吃子、无升王", details["summary"])

        resigned = self.fresh(F_CAPTURE)
        self.game.concede(resigned)
        details = self.game.scene_details(self.game.public(resigned))
        self.assertIn("AI伙伴（黑方）赢下这局", details["summary"])
        self.assertIn("一方认输", details["summary"])

    def test_scene_details_pvp_uses_seat_names_and_flags(self):
        data = self.pvp()
        details = self.game.scene_details(self.game.public(data))
        self.assertIs(details["pvp"], True)
        self.assertEqual(details["seat_names"], list(NAMES))
        self.assertEqual(details["outcome"], "")
        for phrase in ("西洋跳棋", "轮到阿红（红方）", "红方剩 12 子", "黑方剩 12 子"):
            self.assertIn(phrase, details["summary"])
        for phrase in ("AI伙伴", "用户（"):
            self.assertNotIn(phrase, details["summary"])
        self.play(data, (5, 2), (4, 3))
        details = self.game.scene_details(self.game.public(data))
        self.assertIn("轮到阿黑（黑方）", details["summary"])
        self.assertNotIn("AI伙伴", details["summary"])
        self.assertEqual(details["next"], "ai")
        self.assertEqual(details["outcome"], "")

        red_win = self.pvp(F_RED_WIPES)
        self.play(red_win, (5, 2), (3, 4))
        details = self.game.scene_details(self.game.public(red_win))
        self.assertEqual(details["status"], "user_won")
        self.assertEqual(details["outcome"], "user_won")
        self.assertIn("阿红（红方）赢下这局", details["summary"])
        self.assertIn("黑方剩", details["summary"])
        self.assertNotIn("用户（红方）", details["summary"])

        black_win = self.pvp(F_BLACK_WIPES, next_turn="ai")
        self.play(black_win, (2, 5), (4, 3))
        details = self.game.scene_details(self.game.public(black_win))
        self.assertEqual(details["status"], "bot_won")
        self.assertEqual(details["outcome"], "bot_won")
        self.assertIn("阿黑（黑方）赢下这局", details["summary"])
        self.assertNotIn("AI伙伴", details["summary"])

        draw = self.pvp(F_DRAW, no_progress=39)
        self.play(draw, (7, 0), (6, 1))
        details = self.game.scene_details(self.game.public(draw))
        self.assertEqual(details["status"], "draw")
        self.assertIn("双方和棋", details["summary"])
        self.assertIs(details["pvp"], True)
        self.assertEqual(details["seat_names"], list(NAMES))

    def test_scene_details_is_robust_to_bad_views(self):
        self.assertIsNone(self.game.scene_details(None))
        self.assertIsNone(self.game.scene_details({}))
        self.assertIsNone(self.game.scene_details("junk"))
        for bad in (
            {"status": "weird", "next": "weird", "board": "oops", "recent_moves": "bad",
             "last_move": {"seat": 0}, "move_count": "x", "pieces": "bad", "pvp": True,
             "seat_names": "bad"},
            {"status": "user_won", "outcome": "user_won", "board": [[99] * 8 for _ in range(8)],
             "recent_moves": [{}, None, 3], "end_reason": "weird"},
            {"status": "playing", "next": "ai", "board": F_CAPTURE, "recent_moves": [
                {"seat": 0, "from": [5, 2], "to": [4, 3], "captured": "bad", "promoted": "yes"}]},
            {"status": "stopped", "outcome": "stopped", "board": F_DRAW},
        ):
            with self.subTest(bad=repr(bad)[:60]):
                details = self.game.scene_details(bad)
                self.assertIsInstance(details, dict)
                self.assertIsInstance(details["summary"], str)
                self.assertTrue(details["summary"])
                self.assertIn("move_count", details)
                self.assertIn("status", details)
                json.dumps(details, ensure_ascii=False)
        # Scene details never mutate the view they inspect.
        view = self.game.public(self.pvp(F_DRAW))
        snapshot = copy.deepcopy(view)
        self.game.scene_details(view)
        self.assertEqual(view, snapshot)

    def test_describe_action_solo(self):
        data = self.fresh(F_CAPTURE)
        before = copy.deepcopy(data)
        quiet = self.game.describe_action(data, self.payload((7, 0), (6, 1)))
        self.assertEqual(data, before)
        for phrase in ("你把", "自己的红兵", "从第 8 行第 1 列走到第 7 行第 2 列"):
            self.assertIn(phrase, quiet)
        jump = self.game.describe_action(data, self.payload((5, 2), (3, 4)))
        self.assertEqual(data, before)
        for phrase in ("你把", "红兵", "从第 6 行第 3 列跳到第 4 行第 5 列",
                       "想吃掉黑兵", "第 5 行第 4 列"):
            self.assertIn(phrase, jump)
        promo = self.game.describe_action(self.fresh(F_PROMO_JUMP), self.payload((2, 1), (0, 3)))
        for phrase in ("跳到第 1 行第 4 列", "升王"):
            self.assertIn(phrase, promo)
        self.assertIn("没能看懂", self.game.describe_action(data, "hello"))
        self.assertIn("没能看懂", self.game.describe_action(data, json.dumps({"action": "move"})))
        empty = self.game.describe_action(data, self.payload((3, 0), (2, 1)))
        self.assertIn("不是红方的棋子", empty)
        # AI-side description uses "我".
        after = self.game.start({}, random.Random(1))
        self.game.advance(after, self.payload((5, 2), (4, 3)), random.Random(1))
        desc = self.game.describe_action(after, self.payload((2, 3), (3, 4)))
        self.assertIn("我把自己的黑兵", desc)

    def test_describe_action_pvp_and_bad_data(self):
        data = self.pvp()
        desc = self.game.describe_action(data, self.payload((5, 2), (4, 3)))
        for phrase in ("阿红", "自己的红兵", "第 6 行第 3 列", "第 5 行第 4 列"):
            self.assertIn(phrase, desc)
        self.assertNotIn("你", desc)
        self.play(data, (5, 2), (4, 3))
        desc = self.game.describe_action(data, self.payload((2, 3), (3, 4)))
        for phrase in ("阿黑", "自己的黑兵", "第 3 行第 4 列", "第 4 行第 5 列"):
            self.assertIn(phrase, desc)
        self.assertIn("没能看懂", self.game.describe_action(data, "not json"))
        self.assertIsInstance(self.game.describe_action(None, self.payload((5, 2), (4, 3))), str)
        self.assertIsInstance(self.game.describe_action({"board": "bad"}, "x"), str)
        # A PvP jump description stays neutral (no "我/你").
        cap = self.pvp(F_CAPTURE)
        desc = self.game.describe_action(cap, self.payload((5, 2), (3, 4)))
        self.assertIn("阿红", desc)
        self.assertIn("想吃掉黑兵", desc)
        self.assertNotIn("你", desc)
        self.assertNotIn("我", desc)

    def test_ai_delay_contract(self):
        data = self.game.start({}, random.Random(1))
        self.assertIsNone(self.game.ai_delay(data))  # human turn
        self.play(data, (5, 2), (4, 3))
        delay = self.game.ai_delay(data)
        self.assertIsNotNone(delay)
        self.assertGreaterEqual(delay, 0.3)
        self.assertLessEqual(delay, 0.55)
        self.assertEqual(delay, self.game.AI_DELAY)
        # human's turn again -> None
        asyncio.run(self.game.ai_turn(data, random.Random(2), None))
        self.assertEqual(data["next"], "human")
        self.assertIsNone(self.game.ai_delay(data))
        # chain response is quicker than the opening delay
        chain = self.fresh(F_AI_CHAIN, next_turn="ai")
        self.assertEqual(self.game.ai_delay(chain), self.game.AI_DELAY)
        asyncio.run(self.game.ai_turn(chain, random.Random(2), None))
        self.assertEqual(chain["next"], "ai")
        self.assertIsNotNone(chain["chain"])
        self.assertEqual(self.game.ai_delay(chain), self.game.CHAIN_AI_DELAY)
        self.assertLess(self.game.ai_delay(chain), self.game.AI_DELAY)
        # non-dict / finished / PvP never schedule
        self.assertIsNone(self.game.ai_delay(None))
        self.assertIsNone(self.game.ai_delay({}))
        finished = self.fresh(F_RED_WIPES)
        self.play(finished, (5, 2), (3, 4))
        self.assertIsNone(self.game.ai_delay(finished))
        pvp = self.pvp(F_AI_CHAIN, next_turn="ai")
        self.assertIsNone(self.game.ai_delay(pvp))
        self.assertIsNone(self.game.ai_delay(self.game.start({"pvp": True}, random.Random(1))))


if __name__ == "__main__":
    unittest.main()
