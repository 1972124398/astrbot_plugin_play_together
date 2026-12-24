"""Tests for Ultimate Tic-Tac-Toe (终极井字棋): rules, AI, PvP/party and projections.

Run from the repository folder (with a writable TEMP/TMP):

    python -m unittest tests.test_ultimate_ttt -v

The suite imports the rule module directly (plus ``framework.pvp_turn_state``
and a couple of read-only helpers from ``state``) and never depends on the
shared game registry: every fixture is built with ``UltimateTttGame.start`` and
plain moves, so it works before or after the lead wires ``ultimate_ttt`` in.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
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

from astrbot_plugin_play_together import ultimate_ttt as uttt  # noqa: E402
from astrbot_plugin_play_together.ultimate_ttt import (  # noqa: E402
    AI,
    AI_DELAY,
    AI_MAX_DEPTH,
    AI_NODE_LIMIT,
    AI_TIME_LIMIT,
    BOARD_COUNT,
    CELL_COUNT,
    DRAW,
    END_REASONS,
    HUMAN,
    LINES,
    MACRO_LINES,
    O,
    RECENT_LIMIT,
    TERMINAL,
    ULTIMATE_TTT_KEYS,
    X,
    UltimateTttGame,
    _board_ok,
    _clean_move,
    _derive_macro,
    _flatten,
    _has_local_win,
    _immediate_macro_win,
    _legal_move_pairs,
    _macro_completes,
    _macro_win,
    _make_move,
    _normalize_active,
    _safe_boards,
    choose_move,
    parse_action,
)
from astrbot_plugin_play_together.framework import pvp_turn_state  # noqa: E402
from astrbot_plugin_play_together.game_api import BOARD_GAMES, Game, Turn  # noqa: E402

NAMES = ("阿九", "阿宫")
PAYLOAD_JSON = '{"action":"move","board":%d,"cell":%d}'
SOLO_PUBLIC_KEYS = {
    "game_name", "boards", "macro", "active", "next", "status", "outcome", "finished",
    "end_reason", "move_count", "last_move", "recent_moves", "macro_winning_line",
    "local_winning_lines", "legal_boards", "legal", "legal_moves", "rules",
    "coordinates", "last_event",
}
PVP_PUBLIC_KEYS = SOLO_PUBLIC_KEYS | {"pvp", "seat_names"}
MOVE_KEYS = {"board", "cell", "seat", "piece"}
LEGAL_KEYS = {"board", "cell", "seat"}

# A full local board with no three-in-a-row: X O X / X O O / O X X.
DRAW_X = (0, 2, 3, 7, 8)
DRAW_O = (1, 4, 5, 6)


def payload(board, cell):
    return PAYLOAD_JSON % (board, cell)


def drawn_cells():
    return [(b, c) for b in range(BOARD_COUNT) for c in DRAW_X], \
        [(b, c) for b in range(BOARD_COUNT) for c in DRAW_O]


def room(phase="playing", outcome=""):
    return SimpleNamespace(phase=phase, outcome=outcome)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
class UltimateMixin:
    def setUp(self):
        self.game = UltimateTttGame()
        self.rng = random.Random(20261224)

    def build(self, x_cells=(), o_cells=(), active=-1, next_side="human",
              pvp=False, names=NAMES, **overrides):
        """A hand-built state whose macro list is derived from its stones."""
        config = {"pvp": True, "seat_names": list(names)} if pvp else {}
        data = self.game.start(config, random.Random(1))
        for b, c in x_cells:
            data["boards"][b][c] = X
        for b, c in o_cells:
            data["boards"][b][c] = O
        flat = _flatten(data["boards"])
        data["macro"], _ = _derive_macro(flat)
        data["active"] = active
        data["next"] = next_side
        data["move_count"] = len(x_cells) + len(o_cells)
        data.update(overrides)
        return data

    def pvp(self, x_cells=(), o_cells=(), **kwargs):
        return self.build(x_cells, o_cells, pvp=True, **kwargs)

    def play(self, data, b, c, rng=None):
        return self.game.advance(data, payload(b, c), rng or self.rng)

    def reject(self, data, raw, *needles):
        """Assert an advance() payload is rejected with zero state mutation."""
        before = copy.deepcopy(data)
        turn = self.game.advance(data, raw, random.Random(9))
        self.assertEqual(data, before, "an illegal payload must not mutate the game")
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertIsInstance(turn.facts, str)
        self.assertTrue(turn.facts.strip())
        for needle in needles:
            self.assertIn(needle, turn.facts)
        return turn

    def legal_pairs(self, data):
        view = self.game.public(data)
        return [(m["board"], m["cell"]) for m in view["legal"]]

    def first_legal(self, data, index=0):
        moves = self.legal_pairs(data)
        return moves[index % len(moves)]

    def owner_boards(self, side, boards=(0, 1)):
        cells = []
        for b in boards:
            cells.extend([(b, 0), (b, 1), (b, 2)])
        return cells

    # Tactical AI fixtures -------------------------------------------------
    def immediate_win_for_o(self):
        """O owns 0 and 1; O has 0,1 in board 2 and may play at 2 to win the macro."""
        x = [(2, 8), (3, 8), (5, 8), (6, 8), (7, 8), (8, 8)]
        o = [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1)]
        return self.build(x, o, active=2, next_side="ai")

    def must_block_for_o(self):
        """X owns 0,1 and threatens (2,2); every other O move gives X the macro win."""
        x = [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1)]
        x += [(b, c) for b in range(3, 9) for c in DRAW_X]
        o = [(2, 3), (2, 6)] + [(b, c) for b in range(3, 9) for c in DRAW_O]
        return self.build(x, o, active=2, next_side="ai")

    def gift_trap_for_o(self):
        """X threatens board 2; O must play board 4 at a cell that does not send X there."""
        x = [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1), (4, 8), (4, 0)]
        o = [(2, 5), (2, 6), (4, 4)]
        return self.build(x, o, active=4, next_side="ai")


# ===========================================================================
# Metadata and static text
# ===========================================================================
class UltimateMetadataTests(UltimateMixin, unittest.TestCase):
    def test_contract_metadata(self):
        self.assertEqual(ULTIMATE_TTT_KEYS, ("ultimate_ttt",))
        self.assertTrue(issubclass(UltimateTttGame, Game))
        self.assertEqual(UltimateTttGame.name, "终极井字棋")
        self.assertEqual(UltimateTttGame.short_name, "终极井字")
        self.assertEqual(UltimateTttGame.icon, "九")
        self.assertIs(UltimateTttGame.category, BOARD_GAMES)
        self.assertEqual(UltimateTttGame.duration, "5–10 分钟")
        self.assertEqual(UltimateTttGame.web_script, "games/ultimate-ttt.js")
        self.assertFalse(UltimateTttGame.companion_speech)
        self.assertEqual(set(UltimateTttGame.player_roles), {"human", "ai"})
        controls = UltimateTttGame().controls({})
        self.assertEqual(controls, {"type": "custom", "again_label": "再来一局", "concede_label": "认输"})

    def test_description_fits_two_line_game_card(self):
        description = UltimateTttGame.description
        self.assertIsInstance(description, str)
        self.assertGreaterEqual(len(description.strip()), 8)
        self.assertLessEqual(len(description), 28, "library cards clip .library-description at two lines")
        self.assertNotIn("\n", description)

    def test_quick_messages_are_complete(self):
        messages = UltimateTttGame.quick_messages
        self.assertIsInstance(messages, tuple)
        self.assertGreaterEqual(len(messages), 3)
        for label, prompt in messages:
            self.assertTrue(isinstance(label, str) and label.strip())
            self.assertTrue(isinstance(prompt, str) and len(prompt.strip()) >= 6)

    def test_aliases_include_english_and_chinese_and_do_not_collide(self):
        own = set(UltimateTttGame.aliases)
        self.assertTrue({"ultimate_ttt", "ultimate tic-tac-toe", "uttt", "终极井字棋"} <= own)
        for alias in own:
            self.assertEqual(alias, alias.strip())
            self.assertTrue(alias)
        try:
            from astrbot_plugin_play_together.games import GAMES, game_terms
            for key, handler in GAMES.items():
                if key == "ultimate_ttt":
                    continue
                self.assertTrue(own.isdisjoint(game_terms(key, handler)),
                                f"alias collision between ultimate_ttt and {key}")
        except ImportError:  # registry not wired yet: nothing to collide with
            pass

    def test_module_does_not_import_the_registry(self):
        source = Path(uttt.__file__).read_text(encoding="utf-8")
        for forbidden in ("from .games", "from .framework", "PVP_GAMES", "from .main", "from .state"):
            self.assertNotIn(forbidden, source)

    def test_opening_solo_explains_all_core_rules(self):
        turn = self.game.opening(self.game.start({}, random.Random(1)))
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        for phrase in ("你执 X", "我执 O", "先手", "后手", "3×3", "格子编号", "自由选盘",
                       "三连", "永久关闭", "平局", "和棋", "任意小盘"):
            self.assertIn(phrase, turn.facts, phrase)
        self.assertNotIn("双人", turn.facts)
        self.assertNotIn("伙伴的", turn.facts)

    def test_opening_pvp_uses_seat_names_without_solo_wording(self):
        data = self.pvp()
        turn = self.game.opening(data)
        for phrase in ("双人", NAMES[0], NAMES[1], "X", "O", "先手", "后手", "自由选盘", "和棋"):
            self.assertIn(phrase, turn.facts, phrase)
        for phrase in ("我执", "你执", "伙伴"):
            self.assertNotIn(phrase, turn.facts, phrase)

    def test_instructions_solo_and_pvp(self):
        data = self.game.start({}, random.Random(1))
        solo = self.game.instructions(data)
        for phrase in ("Ultimate Tic-Tac-Toe", "9 个 3×3", "0–8", "X 先手", "第 c 格",
                       "第 c 宫", "永久关闭", "平局封盘", "大局", "和棋", "发亮的空格",
                       "当前共走了", "轮到", "可自由选择"):
            self.assertIn(phrase, solo, phrase)
        pvp = self.game.instructions(self.pvp())
        for phrase in ("双人对战", NAMES[0], NAMES[1], "X（先手", "O（后手", "当前共走了"):
            self.assertIn(phrase, pvp, phrase)
        for phrase in ("伙伴", "AI 伙伴", "你执"):
            self.assertNotIn(phrase, pvp, phrase)

    def test_situation_sentence_reflects_forced_and_free_choice(self):
        data = self.game.start({}, random.Random(1))
        self.assertIn("可自由选择", self.game._situation_sentence(data))
        self.assertIn("第 1 宫", self.game._situation_sentence(data))
        self.play(data, 2, 5)
        sentence = self.game._situation_sentence(data)
        self.assertIn("必须下第 6 宫", sentence)
        self.assertIn("轮到伙伴", sentence)
        data = self.build([(0, 0)], active=0)
        self.assertIn("必须下第 1 宫", self.game._situation_sentence(data))


# ===========================================================================
# Start state, public projection and corruption resistance
# ===========================================================================
class UltimateStartPublicTests(UltimateMixin, unittest.TestCase):
    def test_start_initial_state(self):
        data = self.game.start({}, random.Random(1))
        self.assertEqual(data["boards"], [[0] * 9 for _ in range(9)])
        self.assertEqual(data["macro"], [0] * 9)
        self.assertEqual(data["active"], -1)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["outcome"], "")
        self.assertFalse(data["finished"])
        self.assertEqual(data["end_reason"], "")
        self.assertEqual(data["move_count"], 0)
        self.assertIsNone(data["last_move"])
        self.assertEqual(data["recent_moves"], [])
        self.assertEqual(data["macro_winning_line"], [])
        self.assertEqual(data["local_winning_lines"], [])
        self.assertNotIn("pvp", data)
        self.assertNotIn("best_score", data)

    def test_initial_public_view_is_complete(self):
        view = self.game.public(self.game.start({}, random.Random(1)))
        self.assertEqual(set(view), SOLO_PUBLIC_KEYS)
        self.assertEqual(view["game_name"], "终极井字棋")
        self.assertEqual(view["active"], -1)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["outcome"], "")
        self.assertFalse(view["finished"])
        self.assertEqual(view["end_reason"], "")
        self.assertEqual(view["move_count"], 0)
        self.assertIsNone(view["last_move"])
        self.assertEqual(view["recent_moves"], [])
        self.assertEqual(view["macro"], [0] * 9)
        self.assertEqual(view["macro_winning_line"], [])
        self.assertEqual(view["local_winning_lines"], [])
        self.assertEqual(view["legal_boards"], list(range(9)))
        self.assertEqual(len(view["legal"]), 81)
        self.assertEqual(view["legal"], view["legal_moves"])
        self.assertEqual(len(view["legal_moves"]), 81)
        for item in view["legal"]:
            self.assertEqual(set(item), LEGAL_KEYS)
            self.assertEqual(item["seat"], 0)
        self.assertTrue(view["rules"])
        self.assertIn("3×3", view["rules"])
        self.assertIn("active=-1", view["coordinates"])
        self.assertIn("新局开始", view["last_event"])
        self.assertNotIn("pvp", view)
        self.assertNotIn("seat_names", view)
        self.assertNotIn("best_score", view)
        self.assertNotIn("answer", view)

    def test_public_is_a_deep_copy(self):
        data = self.build([(0, 0), (0, 1)], [(4, 4)], active=0)
        view = self.game.public(data)
        view["boards"][0][0] = 0
        view["boards"][1][1] = 2
        view["macro"][0] = 2
        view["legal"].clear()
        view["legal_moves"].append({"board": 75, "cell": 75, "seat": 9})
        view["legal_boards"].append(99)
        view["coordinates"] = "mutated"
        self.assertEqual(data["boards"][0][0], 1)
        self.assertEqual(data["boards"][1][1], 0)
        self.assertEqual(data["macro"][0], 0)
        self.assertEqual(len(self.game.public(data)["legal"]), 7)
        again = self.game.public(data)
        self.assertEqual(again["legal_boards"], [0])
        self.assertEqual(again["boards"][4][4], 2)
        self.assertTrue(again["coordinates"].startswith("棋盘由"))

    def test_public_pvp_fields_and_defaults(self):
        data = self.pvp(names=(" 阿九 ", "阿宫"))
        view = self.game.public(data)
        self.assertEqual(set(view), PVP_PUBLIC_KEYS)
        self.assertTrue(view["pvp"])
        self.assertEqual(view["seat_names"], ["阿九", "阿宫"])
        plain = self.game.start({"pvp": True}, random.Random(1))
        self.assertEqual(self.game.public(plain)["seat_names"], ["玩家 1", "玩家 2"])
        junk = self.game.start({"pvp": True, "seat_names": ["", "  ", 5, "x"]}, random.Random(1))
        self.assertEqual(self.game.public(junk)["seat_names"], ["玩家 1", "玩家 2"])
        solo = self.game.start({"pvp": False, "seat_names": list(NAMES)}, random.Random(1))
        self.assertNotIn("pvp", self.game.public(solo))
        self.assertNotIn("seat_names", self.game.public(solo))

    def test_public_viewer_variants_have_no_hidden_information(self):
        data = self.build([(2, 4)], [(4, 4)], active=4, next_side="ai", pvp=True)
        base = self.game.public(data, "human")
        self.assertEqual(self.game.public(data, "ai"), base)
        self.assertEqual(self.game.public(data, None), base)

    def test_public_corrupt_inputs_never_raise(self):
        junk = [
            None, {}, [], "x", 42, {"boards": None}, {"boards": []},
            {"boards": [[0] * 9] * 8}, {"boards": [[0] * 9] * 10},
            {"boards": [[0] * 8] * 9}, {"boards": [None] * 9},
            {"boards": [["1"] * 9] * 9}, {"boards": [[True] * 9] * 9},
            {"boards": [[9] * 9] * 9}, {"boards": [[-1] * 9] * 9},
            {"boards": [[1.5] * 9] * 9},
        ]
        for raw in junk:
            view = self.game.public(raw)
            self.assertIsInstance(view, dict)
            self.assertEqual(view["status"], "playing")
            self.assertEqual(view["next"], "human")
            self.assertEqual(view["active"], -1)
            self.assertEqual(len(view["boards"]), 9)
            for line in view["boards"]:
                self.assertEqual(len(line), 9)
            self.assertEqual(view["macro"], [0] * 9)
            self.assertEqual(view["legal"], view["legal_moves"])
            self.assertLessEqual(len(view["legal"]), 81)
            self.assertIsInstance(view["last_event"], str)
            json.dumps(view, ensure_ascii=False)

    def test_public_sanitizes_boards_and_recomputes_macro(self):
        data = self.build([(0, 0), (0, 1), (0, 2)], [(4, 4)])
        data["macro"] = [0] * 9
        view = self.game.public(data)
        self.assertEqual(view["macro"][0], X)
        self.assertEqual(view["local_winning_lines"],
                         [{"board": 0, "piece": X, "line": [0, 1, 2]}])
        view["boards"][0][0] = 2  # tamper copy only
        data["boards"][0][0] = "x"
        data["boards"][0][1] = 99
        safe = self.game.public(data)
        self.assertEqual(safe["boards"][0][0], 0)
        self.assertEqual(safe["boards"][0][1], 0)
        self.assertEqual(safe["boards"][0][2], X)
        self.assertEqual(safe["macro"][0], 0)
        self.assertEqual(safe["local_winning_lines"], [])

    def test_public_derives_terminal_status_from_a_winning_board(self):
        # X owns 0 and 1 and completes 0-1-2 on the board; raw status says playing.
        data = self.build([(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1), (2, 2)],
                          [(4, 4)], active=2)
        data["status"] = "playing"
        self.assertTrue(data["finished"] is False)
        view = self.game.public(data)
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["outcome"], "user_won")
        self.assertTrue(view["finished"])
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["end_reason"], "macro_line")
        self.assertEqual(view["macro_winning_line"], [0, 1, 2])
        self.assertEqual(view["legal"], [])
        self.assertEqual(view["legal_boards"], [])
        self.assertEqual(view["active"], -1)
        self.assertIn("大局三连", view["last_event"])

    def test_public_macro_winning_line_for_o(self):
        x = [(4, 4)]
        o = [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1), (2, 2)]
        data = self.build(x, o, pvp=True, next_side="finished")
        view = self.game.public(data)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["end_reason"], "macro_line")
        self.assertEqual(view["macro_winning_line"], [0, 1, 2])
        self.assertEqual(view["macro"], [2, 2, 2, 0, 0, 0, 0, 0, 0])
        self.assertEqual(len(view["local_winning_lines"]), 3)

    def test_public_derives_all_closed_draw(self):
        x, o = drawn_cells()
        data = self.build(x, o)
        data["status"] = "playing"
        view = self.game.public(data)
        self.assertEqual(view["status"], "draw")
        self.assertEqual(view["outcome"], "draw")
        self.assertEqual(view["end_reason"], "all_closed")
        self.assertEqual(view["macro"], [DRAW] * 9)
        self.assertEqual(view["macro_winning_line"], [])
        self.assertEqual(view["local_winning_lines"], [])
        self.assertTrue(view["finished"])

    def test_public_active_points_to_closed_board_becomes_free(self):
        x = [(0, 0), (0, 1), (0, 2)]
        data = self.build(x, [(4, 4)], active=0)
        view = self.game.public(data)
        self.assertEqual(view["active"], -1)
        self.assertEqual(view["legal_boards"], [1, 2, 3, 4, 5, 6, 7, 8])
        self.assertEqual(len(view["legal"]), 8 * 9 - 1)
        self.assertTrue(all(item["board"] != 0 for item in view["legal"]))
        for bad in (99, -2, "0", None, True, 3.0, [0, 0], {}):
            data["active"] = bad
            self.assertEqual(self.game.public(data)["active"], -1, repr(bad))

    def test_public_active_points_to_full_drawn_board_becomes_free(self):
        x, o = drawn_cells()
        data = self.build(x, o, active=3)
        # All boards are closed here, so make board 3 the only closed one instead.
        data = self.build([(3, c) for c in DRAW_X], [(3, c) for c in DRAW_O], active=3)
        view = self.game.public(data)
        self.assertEqual(view["macro"][3], DRAW)
        self.assertEqual(view["active"], -1)
        self.assertEqual(view["legal_boards"], [0, 1, 2, 4, 5, 6, 7, 8])

    def test_public_forced_active_limits_legal_moves(self):
        data = self.build([(0, 0), (4, 0)], [], active=4)
        view = self.game.public(data)
        self.assertEqual(view["active"], 4)
        self.assertEqual(view["legal_boards"], [4])
        self.assertEqual(len(view["legal"]), 8)
        self.assertTrue(all(item["board"] == 4 for item in view["legal"]))
        self.assertTrue(all(item["seat"] == 0 for item in view["legal"]))
        self.assertNotIn({"board": 4, "cell": 0, "seat": 0}, view["legal"])

    def test_public_recent_moves_capped_and_filtered(self):
        data = self.game.start({}, random.Random(1))
        data["recent_moves"] = [None, "x", {"board": 9, "cell": 0, "seat": 0, "piece": 1}]
        for i in range(20):
            data["recent_moves"].append({"board": i % 9, "cell": i % 9, "seat": i % 2,
                                         "piece": i % 2 + 1, "junk": "x"})
        data["move_count"] = 20
        view = self.game.public(data)
        self.assertEqual(len(view["recent_moves"]), RECENT_LIMIT)
        self.assertEqual(len(view["recent_moves"]), 12)
        for item in view["recent_moves"]:
            self.assertEqual(set(item), MOVE_KEYS)
        self.assertEqual(view["recent_moves"][-1]["board"], 1)
        self.assertEqual(view["recent_moves"][-1]["cell"], 1)
        self.assertEqual(view["last_move"], view["recent_moves"][-1])
        self.assertEqual(view["move_count"], 20)

    def test_public_last_move_inference_and_sanitising(self):
        data = self.build([(2, 3)], [(3, 2)], active=3, next_side="ai")
        data["last_move"] = {"board": 3, "cell": 2, "piece": 2}  # seat inferred from piece
        view = self.game.public(data)
        self.assertEqual(view["last_move"], {"board": 3, "cell": 2, "seat": 1, "piece": 2})
        data["last_move"] = {"board": 3, "cell": 2, "seat": 0, "piece": 2}  # seat wins
        self.assertEqual(self.game.public(data)["last_move"], {"board": 3, "cell": 2, "seat": 0, "piece": 1})
        data["last_move"] = {"board": 99, "cell": 2, "seat": 0, "piece": 1}
        data["recent_moves"] = [{"board": 3, "cell": 2, "seat": 1, "piece": 2}]
        self.assertEqual(self.game.public(data)["last_move"], data["recent_moves"][0])
        data["last_move"] = "nope"
        data["recent_moves"] = []
        self.assertIsNone(self.game.public(data)["last_move"])

    def test_public_end_reason_whitelist(self):
        data = self.build([(0, 0), (0, 1), (0, 2)], [], active=-1)
        data["status"] = "stopped"
        data["outcome"] = "stopped"
        data["end_reason"] = "something-else"
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["end_reason"], "")
        data["end_reason"] = "abandoned"
        self.assertEqual(self.game.public(data)["end_reason"], "abandoned")
        self.assertEqual(view["active"], -1)
        self.assertEqual(view["legal"], [])
        self.assertEqual(view["legal_boards"], [])

    def test_public_move_count_and_status_fallbacks(self):
        data = self.game.start({}, random.Random(1))
        data["move_count"] = -5
        self.assertEqual(self.game.public(data)["move_count"], 0)
        data["move_count"] = "9"
        self.assertEqual(self.game.public(data)["move_count"], 0)
        data["status"] = "weird"
        view = self.game.public(data)
        self.assertEqual(view["status"], "playing")
        self.assertFalse(view["finished"])
        data["status"] = "draw"
        view = self.game.public(data)
        self.assertEqual(view["outcome"], "draw")
        self.assertTrue(view["finished"])
        self.assertEqual(view["next"], "finished")

    def test_public_never_returns_private_lists(self):
        data = self.build([(0, 0)], [(4, 4)], active=4, next_side="ai")
        view = self.game.public(data)
        self.assertIsNot(view["boards"], data["boards"])
        self.assertIsNot(view["boards"][0], data["boards"][0])
        self.assertIsNot(view["macro"], data["macro"])
        self.assertIsNot(view["recent_moves"], data["recent_moves"])
        self.assertIsNot(view["local_winning_lines"], data["local_winning_lines"])


# ===========================================================================
# Core rules: forced board, local closure, macro win, draw
# ===========================================================================
class UltimateRulesTests(UltimateMixin, unittest.TestCase):
    def test_first_move_may_choose_any_board_and_cell(self):
        data = self.game.start({}, random.Random(1))
        self.assertEqual(self.game.public(data)["legal_boards"], list(range(9)))
        turn = self.play(data, 2, 5)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(data["boards"][2][5], X)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["active"], 5)
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["last_move"], {"board": 2, "cell": 5, "seat": 0, "piece": 1})
        self.assertEqual(data["recent_moves"], [data["last_move"]])
        self.assertEqual(data["macro"], [0] * 9)
        self.assertIn("第 3 宫第 6 格", turn.facts)
        self.assertIn("必须下第 6 宫", turn.facts)
        self.assertIn("轮到我", turn.facts)

    def test_forced_board_must_be_obeyed(self):
        data = self.build([(2, 5)], [], active=5, next_side="ai", pvp=True)
        o = self.play(data, 5, 0)
        self.assertEqual(data["boards"][5][0], O)
        self.assertEqual(data["active"], 0)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["last_move"], {"board": 5, "cell": 0, "seat": 1, "piece": 2})
        self.assertIn("第 6 宫第 1 格", o.facts)
        self.assertIn("必须下第 1 宫", o.facts)
        self.assertIn("轮到阿九", o.facts)
        self.reject(data, payload(1, 0), "必须下", "第 1 宫")
        self.assertEqual(data["boards"][1][0], 0)

    def test_various_legal_first_moves_round_trip(self):
        for b in range(9):
            data = self.pvp()
            c = (b * 5 + 3) % 9
            self.play(data, b, c)
            self.assertEqual(data["active"], c)
            self.assertEqual(data["boards"][b][c], X)
            self.assertEqual(data["next"], "ai")
            # O must answer inside board c; then the forced chain continues.
            oc = (c + 2) % 9
            if oc == c:
                oc = (oc + 1) % 9
            self.play(data, c, oc)
            self.assertEqual(data["boards"][c][oc], O)
            self.assertEqual(data["active"], oc)

    def test_local_win_closes_board_even_with_empty_cells(self):
        data = self.build([(0, 0), (0, 1)], [(0, 4), (0, 8)], active=0)
        view = self.game.public(data)
        self.assertEqual(len(view["legal"]), 5)
        turn = self.play(data, 0, 2)
        self.assertFalse(turn.finished)
        self.assertEqual(data["macro"][0], X)
        self.assertEqual(data["boards"][0], [1, 1, 1, 0, 2, 0, 0, 0, 2])
        self.assertEqual(data["active"], -1)  # closed board -> free choice
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["macro_winning_line"], [])
        self.assertEqual(data["local_winning_lines"],
                         [{"board": 0, "piece": X, "line": [0, 1, 2]}])
        self.assertIn("小盘三连", turn.facts)
        self.assertIn("第 1 宫归X方", turn.facts)
        self.assertIn("自由选择", turn.facts)
        self.assertIn("轮到我", turn.facts)
        after = self.game.public(data)
        self.assertEqual(after["macro"][0], X)
        self.assertEqual(after["active"], -1)
        self.assertEqual(after["legal_boards"], [1, 2, 3, 4, 5, 6, 7, 8])
        self.assertTrue(all(item["board"] != 0 for item in after["legal"]))
        self.assertNotIn(0, {item["board"] for item in after["legal"]})

    def test_closed_board_empty_cells_are_not_legal(self):
        data = self.build([(0, 0), (0, 1), (0, 2)], [(4, 4)], active=-1)
        before = copy.deepcopy(data)
        self.reject(data, payload(0, 5), "第 1 宫", "已经结束")
        self.assertEqual(len(self.legal_pairs(data)), 8 * 9 - 1)  # 8 open boards, board 4 has O at 4
        self.assertTrue(all(b != 0 for b, _ in self.legal_pairs(data)))
        self.assertEqual(data, before)

    def test_target_board_rule_when_board_stays_open(self):
        # X plays cell 3 in board 1 -> the opponent must play board 3.
        data = self.build([(0, 8)], [], active=1)
        self.play(data, 1, 3)
        self.assertEqual(data["active"], 3)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(self.game.public(data)["legal_boards"], [3])
        self.assertEqual(len(self.legal_pairs(data)), 9)

    def test_target_board_already_closed_gives_free_choice(self):
        # Board 0 is already won; X plays cell 0 in board 4 -> target 0 is closed -> free.
        data = self.build([(0, 0), (0, 1), (0, 2)], [(4, 8)], active=4)
        self.play(data, 4, 0)
        self.assertEqual(data["macro"][0], X)
        self.assertEqual(data["macro"][4], 0)
        self.assertEqual(data["active"], -1)
        view = self.game.public(data)
        self.assertEqual(view["legal_boards"], [1, 2, 3, 4, 5, 6, 7, 8])
        self.assertNotIn({"board": 0, "cell": 0, "seat": 1}, view["legal"])

    def test_target_board_drawn_gives_free_choice(self):
        x = [(3, c) for c in DRAW_X]
        o = [(3, c) for c in DRAW_O]
        data = self.build(x + [(5, 0)], o, active=5)
        self.assertEqual(data["macro"][3], DRAW)
        self.play(data, 5, 3)
        self.assertEqual(data["active"], -1)
        self.assertEqual(data["macro"][5], 0)
        self.assertEqual(data["next"], "ai")

    def test_local_draw_closes_board(self):
        x = [(0, c) for c in DRAW_X if c != 8]
        o = [(0, c) for c in DRAW_O]
        data = self.build(x, o, active=0)
        view = self.game.public(data)
        self.assertEqual(view["macro"][0], 0)
        self.assertEqual(view["legal_boards"], [0])
        self.assertEqual(len(view["legal"]), 1)
        turn = self.play(data, 0, 8)
        self.assertFalse(turn.finished)
        self.assertEqual(data["macro"][0], DRAW)
        self.assertEqual(data["active"], -1)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["local_winning_lines"], [])
        self.assertIn("平局封盘", turn.facts)
        self.assertIn("自由选择", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["macro"][0], DRAW)
        self.assertEqual(view["legal_boards"], list(range(1, 9)))
        self.assertTrue(all(item["board"] != 0 for item in view["legal"]))
        data["next"] = "human"
        self.reject(data, payload(0, 3), "第 1 宫", "已经结束")

    def test_local_win_line_is_recorded_for_both_sides(self):
        data = self.build([(0, 8)], [(0, 0), (0, 1)], active=0, next_side="ai", pvp=True)
        self.play(data, 0, 2)
        self.assertEqual(data["macro"][0], O)
        self.assertEqual(data["local_winning_lines"],
                         [{"board": 0, "piece": O, "line": [0, 1, 2]}])
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["active"], -1)
        self.assertIn("拿下第 1 宫", self.game.public(data)["last_event"])

    def test_move_counter_and_turn_alternation(self):
        data = self.pvp()
        for step in range(6):
            view = self.game.public(data)
            self.assertEqual(view["move_count"], step)
            self.assertEqual(view["next"], "human" if step % 2 == 0 else "ai")
            b, c = self.first_legal(data, index=step * 7)
            self.play(data, b, c)
            self.assertEqual(data["move_count"], step + 1)
            self.assertEqual(len(data["recent_moves"]), step + 1)
        # Third move could close a board? No three-in-a-row with these cells.
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["next"], "human")

    def test_recent_moves_capped_at_twelve(self):
        data = self.pvp()
        seen = []
        for _ in range(30):
            view = self.game.public(data)
            if view["finished"]:
                break
            b, c = self.first_legal(data, index=len(seen) * 11 + 3)
            self.play(data, b, c)
            seen.append({"board": b, "cell": c})
            self.assertLessEqual(len(data["recent_moves"]), RECENT_LIMIT)
            self.assertEqual(data["last_move"]["board"], b)
            self.assertEqual(data["last_move"]["cell"], c)
        self.assertGreater(len(seen), RECENT_LIMIT)
        self.assertEqual(len(data["recent_moves"]), RECENT_LIMIT)
        self.assertEqual([(m["board"], m["cell"]) for m in data["recent_moves"]],
                         [(m["board"], m["cell"]) for m in seen[-RECENT_LIMIT:]])
        self.assertEqual(data["recent_moves"][-1], data["last_move"])
        self.assertTrue(all(set(m) == MOVE_KEYS for m in data["recent_moves"]))

    def test_move_payload_is_echoed_consistently(self):
        data = self.game.start({}, random.Random(1))
        self.play(data, 8, 8)
        self.assertEqual(data["last_move"], {"board": 8, "cell": 8, "seat": 0, "piece": 1})
        data2 = self.build([(0, 0)], [], active=-1, next_side="ai", pvp=True)
        self.play(data2, 0, 1)
        self.assertEqual(data2["last_move"], {"board": 0, "cell": 1, "seat": 1, "piece": 2})
        self.assertEqual(data2["move_count"], 2)

    def test_serialization_round_trip_midgame_and_terminal(self):
        data = self.build([(0, c) for c in DRAW_X if c != 8], [(0, c) for c in DRAW_O],
                          active=0, next_side="human", pvp=True, names=NAMES)
        self.play(data, 0, 8)
        clone = json.loads(json.dumps(data, ensure_ascii=False))
        self.assertEqual(clone, data)
        self.assertEqual(self.game.public(data), self.game.public(clone))
        self.assertEqual(self.game.advance(data, payload(0, 0), self.rng).facts,
                         self.game.advance(clone, payload(0, 0), self.rng).facts)


# ===========================================================================
# All eight lines, both sides; macro win vs all-closed draw
# ===========================================================================
class UltimateWinLineTests(UltimateMixin, unittest.TestCase):
    def test_all_eight_local_lines_for_x_and_o(self):
        for line in LINES:
            for piece in (X, O):
                boards = [[0] * 9 for _ in range(9)]
                for cell in line:
                    boards[3][cell] = piece
                macro, local = _derive_macro(_flatten(boards))
                self.assertEqual(macro[3], piece, (line, piece))
                self.assertEqual(macro.count(0), 8)
                self.assertEqual(local, [{"board": 3, "piece": piece, "line": list(line)}])

    def test_all_eight_local_lines_through_advance(self):
        for line in LINES:
            first, second, last = line
            # X completes the line in board 0.
            data = self.build([(0, first), (0, second)], [(5, 5)], active=0)
            turn = self.play(data, 0, last)
            self.assertEqual(data["macro"][0], X, line)
            self.assertEqual(data["local_winning_lines"][0]["line"], list(line))
            self.assertEqual(data["active"], -1)
            self.assertFalse(turn.finished)
            self.assertEqual(data["next"], "ai")
            # O completes the same line in board 0 in a PvP state.
            data = self.build([(5, 5)], [(0, first), (0, second)], active=0,
                              next_side="ai", pvp=True)
            turn = self.play(data, 0, last)
            self.assertEqual(data["macro"][0], O, line)
            self.assertEqual(data["local_winning_lines"][0]["line"], list(line))
            self.assertEqual(data["next"], "human")
            self.assertEqual(data["active"], -1)

    def test_all_eight_macro_lines_for_both_sides(self):
        for line in MACRO_LINES:
            for side in (X, O):
                x, o = [], []
                for b in range(9):
                    if b in line:
                        cells = [(b, 0), (b, 1), (b, 2)]
                        (x if side == X else o).extend(cells)
                    else:
                        cells_x = [(b, c) for c in DRAW_X]
                        cells_o = [(b, c) for c in DRAW_O]
                        x.extend(cells_x)
                        o.extend(cells_o)
                flat = _flatten(self.build(x, o)["boards"])
                macro, _ = _derive_macro(flat)
                self.assertEqual(macro[line[0]], side)
                self.assertEqual(macro[line[1]], side)
                self.assertEqual(macro[line[2]], side)
                winner, win_line = _macro_win(macro)
                self.assertEqual(winner, side, line)
                self.assertEqual(win_line, list(line))

    def test_all_eight_macro_lines_through_advance_for_x(self):
        for line in MACRO_LINES:
            owner = self.owner_boards(X, line[:2])
            x = owner + [(line[2], 0), (line[2], 1)]
            o = [(line[2], 8)]
            data = self.build(x, o, active=line[2])
            turn = self.play(data, line[2], 2)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "user_won")
            self.assertEqual(data["status"], "user_won")
            self.assertEqual(data["outcome"], "user_won")
            self.assertEqual(data["next"], "finished")
            self.assertEqual(data["end_reason"], "macro_line")
            self.assertEqual(data["active"], -1)
            self.assertEqual(data["macro_winning_line"], list(line))
            self.assertEqual(data["macro"][line[2]], X)
            self.assertEqual(len(self.game.public(data)["legal"]), 0)
            self.assertTrue(self.game.public(data)["finished"])
            self.assertIn("大局三连", turn.facts)
            self.assertIn("你赢下这局", turn.facts)
            self.assertIn("再来一局", turn.facts)

    def test_all_eight_macro_lines_through_advance_for_o_in_pvp(self):
        for line in MACRO_LINES:
            owner = self.owner_boards(O, line[:2])
            o = owner + [(line[2], 0), (line[2], 1)]
            x = [(line[2], 8)]
            data = self.build(x, o, active=line[2], next_side="ai", pvp=True)
            turn = self.play(data, line[2], 2)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "bot_won")
            self.assertEqual(data["status"], "bot_won")
            self.assertEqual(data["outcome"], "bot_won")
            self.assertEqual(data["end_reason"], "macro_line")
            self.assertEqual(data["macro_winning_line"], list(line))
            self.assertEqual(data["next"], "finished")
            self.assertIn(NAMES[1], turn.facts)
            self.assertIn("赢下这局", turn.facts)
            # top-level outcome stays seat-0 relative: bot_won = seat 1 wins.
            info = pvp_turn_state(room("ending", "bot_won"), self.game.public(data))
            self.assertTrue(info["terminal"])
            self.assertEqual(info["winner_seat"], 1)

    def test_macro_win_stops_the_game_even_if_other_boards_remain_open(self):
        x = self.owner_boards(X, (0, 1)) + [(2, 0), (2, 1)]
        o = [(3, 4), (4, 4), (5, 4), (6, 4), (7, 4), (8, 4), (2, 8)]
        data = self.build(x, o, active=2)
        self.assertEqual(data["macro"].count(0), 7)
        self.play(data, 2, 2)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["macro"], [X, X, X, 0, 0, 0, 0, 0, 0])
        self.assertEqual(data["macro_winning_line"], [0, 1, 2])
        view = self.game.public(data)
        self.assertTrue(view["finished"])
        self.assertEqual(view["legal"], [])
        self.assertEqual(view["next"], "finished")
        self.reject(data, payload(3, 0), "已经结束")

    def test_macro_win_only_counts_won_boards_not_draws(self):
        # X owns 0,1 and has won board 2; board 3..5 are draws but that is irrelevant.
        x = self.owner_boards(X, (0, 1)) + [(2, 0), (2, 1)]
        x += [(b, c) for b in (3, 4, 5) for c in DRAW_X]
        o = [(b, c) for b in (3, 4, 5) for c in DRAW_O] + [(2, 8)]
        data = self.build(x, o, active=2)
        view = self.game.public(data)
        self.assertEqual(view["macro"][:6], [1, 1, 0, 3, 3, 3])
        self.assertEqual(view["macro_winning_line"], [])
        self.assertFalse(view["finished"])
        self.play(data, 2, 2)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["macro_winning_line"], [0, 1, 2])

    def test_all_closed_without_macro_line_is_a_draw(self):
        full_x, full_o = drawn_cells()
        x = [(b, c) for b, c in full_x if (b, c) != (8, 8)]
        o = list(full_o)
        data = self.build(x, o, active=8)
        view = self.game.public(data)
        self.assertEqual(view["macro"], [DRAW] * 8 + [0])
        self.assertEqual(view["legal_boards"], [8])
        self.assertEqual(len(view["legal"]), 1)
        turn = self.play(data, 8, 8)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["outcome"], "draw")
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["end_reason"], "all_closed")
        self.assertEqual(data["macro"], [DRAW] * 9)
        self.assertEqual(data["active"], -1)
        self.assertEqual(data["macro_winning_line"], [])
        self.assertIn("大盘和棋", turn.facts)
        self.assertIn("再来一局", turn.facts)
        view = self.game.public(data)
        self.assertTrue(view["finished"])
        self.assertEqual(view["legal"], [])
        self.assertEqual(view["legal_boards"], [])
        self.assertIn("和棋", view["last_event"])
        self.reject(data, payload(8, 8), "已经结束")

    def test_macro_win_takes_precedence_over_all_closed(self):
        x = self.owner_boards(X, (0, 1)) + [(2, 0), (2, 1)]
        o = []
        for b in range(3, 9):
            x += [(b, c) for c in DRAW_X]
            o += [(b, c) for c in DRAW_O]
        o += [(2, 6), (2, 7)]
        data = self.build(x, o, active=2)
        self.assertEqual(data["macro"].count(3), 6)
        self.play(data, 2, 2)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["outcome"], "user_won")
        self.assertEqual(data["end_reason"], "macro_line")
        self.assertEqual(data["macro"], [X, X, X, DRAW, DRAW, DRAW, DRAW, DRAW, DRAW])
        self.assertEqual(data["macro_winning_line"], [0, 1, 2])

    def test_macro_draw_with_three_of_one_side_but_not_a_line(self):
        # X owns 0,1,3 (no line); all others drawn -> draw when the last board closes.
        x = self.owner_boards(X, (0, 1, 3))
        o = []
        for b in (2, 4, 5, 6, 7):
            x += [(b, c) for c in DRAW_X]
            o += [(b, c) for c in DRAW_O]
        # Board 8: full draw except one cell, X to close it.
        x += [(8, c) for c in DRAW_X if c != 8]
        o += [(8, c) for c in DRAW_O]
        data = self.build(x, o, active=8)
        self.assertEqual(data["macro"][:8], [X, X, DRAW, X, DRAW, DRAW, DRAW, DRAW])
        self.play(data, 8, 8)
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["end_reason"], "all_closed")
        self.assertEqual(data["macro_winning_line"], [])

    def test_four_in_a_row_is_not_extra_but_three_closes_the_board(self):
        # Second local three-in-a-row cannot happen: the first closes the board.
        data = self.build([(0, 0), (0, 1), (0, 3), (0, 4)], [(4, 4)], active=0)
        self.play(data, 0, 2)
        self.assertEqual(data["macro"][0], X)
        self.assertEqual(data["local_winning_lines"][0]["line"], [0, 1, 2])
        data["next"] = "human"
        self.reject(data, payload(0, 5), "第 1 宫", "已经结束")
        self.assertEqual(data["macro"][0], X)


# ===========================================================================
# Defensive active handling and illegal inputs
# ===========================================================================
class UltimateIllegalInputTests(UltimateMixin, unittest.TestCase):
    INVALID_PAYLOADS = [
        None, "", "   ", "nope", "{", "[]", "null", 0, 12, 1.5, True, False, [], [0, 0], {},
        {"action": "move"}, {"action": "resign", "board": 0, "cell": 0},
        {"action": 5, "board": 0, "cell": 0},
        {"board": -1, "cell": 0}, {"board": 9, "cell": 0},
        {"board": 0, "cell": -1}, {"board": 0, "cell": 9},
        {"board": 0.0, "cell": 1}, {"board": 0, "cell": 1.0},
        {"board": True, "cell": 1}, {"board": 0, "cell": False},
        {"board": "0", "cell": 1}, {"board": 0, "cell": "1"},
        {"board": None, "cell": 1}, {"board": 0},
        {"board": [3, 0], "cell": 0}, {"board": 0, "cell": [0, 3]},
        {"board": [0], "cell": 0}, {"board": 0, "cell": {}},
        {"board": [0, 0], "cell": [0, 0], "action": "forfeit"},
        {"at": [9, 0]}, {"at": [0, 9]}, {"at": [0]}, {"move": "0,0"},
    ]

    def test_unparseable_payloads_are_rejected_without_mutation(self):
        data = self.build([(0, 0)], [(1, 1)], active=-1, next_side="human")
        for raw in self.INVALID_PAYLOADS:
            self.assertIsNone(parse_action(raw), repr(raw))
            before = copy.deepcopy(data)
            turn = self.game.advance(data, raw, random.Random(9))
            self.assertEqual(data, before, repr(raw))
            self.assertIsInstance(turn, Turn)
            self.assertFalse(turn.finished)
            self.assertIn("没看懂", turn.facts)
        self.assertIsNone(parse_action('[{"board":0,"cell":0}]'))
        self.assertIsNone(parse_action('"{\\"board\\":0,\\"cell\\":0}"'))

    def test_payload_variants_accepted(self):
        cases = [
            ('{"action":"move","board":3,"cell":5}', (3, 5)),
            ('{"action":"move","board":[1,0],"cell":[2,1]}', (3, 7)),
            ('{"board":3,"cell":5}', (3, 5)),
            ('{"action":"place","board":3,"cell":5}', (3, 5)),
            ('{"action":" PLAY ","board":3,"cell":5}', (3, 5)),
            ('{"at":[3,5]}', (3, 5)),
            ('{"move":[3,5]}', (3, 5)),
            ({"board": 3, "cell": 5}, (3, 5)),
            ({"action": "move", "board": [0, 2], "cell": [1, 1]}, (2, 4)),
        ]
        for raw, expected in cases:
            self.assertEqual(parse_action(raw), expected, repr(raw))
        data = self.game.start({}, random.Random(1))
        turn = self.game.advance(data, '{"board":[2,1],"cell":[0,2]}', self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["boards"][7][2], X)
        self.assertEqual(data["last_move"]["board"], 7)
        self.assertEqual(data["last_move"]["cell"], 2)
        self.assertEqual(data["active"], 2)

    def test_out_of_range_coordinates_do_not_mutate(self):
        data = self.game.start({}, random.Random(1))
        for raw in (payload(-1, 0), payload(9, 0), payload(0, -1), payload(0, 9),
                    '{"board":-1,"cell":0}', '{"board":9,"cell":9}'):
            before = copy.deepcopy(data)
            turn = self.game.advance(data, raw, self.rng)
            self.assertEqual(data, before)
            self.assertFalse(turn.finished)
            self.assertIn("没看懂", turn.facts)

    def test_wrong_forced_board_is_rejected(self):
        data = self.build([(4, 4)], [(0, 0)], active=4, next_side="human")
        self.assertIn("必须下", self.reject(data, payload(0, 1), "必须下", "第 5 宫").facts)
        self.reject(data, payload(5, 0), "必须下", "第 5 宫")
        self.reject(data, payload(8, 8), "必须下", "第 5 宫")
        before = copy.deepcopy(data)
        turn = self.play(data, 4, 1)
        self.assertEqual(data["boards"][4][1], X)
        self.assertNotEqual(before, data)
        self.assertEqual(data["active"], 1)

    def test_occupied_cell_is_rejected(self):
        data = self.build([(4, 4)], [], active=4)
        self.reject(data, payload(4, 4), "已经有棋子", "第 5 宫第 5 格")
        data = self.build([(0, 0)], [(4, 4)], active=4, next_side="ai", pvp=True)
        self.reject(data, payload(4, 4), "已经有棋子")

    def test_out_of_turn_in_solo_is_rejected(self):
        data = self.build([(0, 0)], [], active=0, next_side="ai")
        self.reject(data, payload(0, 1), "等我走完")
        data2 = self.build([(0, 0)], [], active=0, next_side="human")
        data2["next"] = "nobody"
        self.reject(data2, payload(0, 1), "轮到哪一方")

    def test_moves_after_finish_are_refused(self):
        data = self.build([(0, 0), (0, 1)], [(0, 4), (0, 8)], active=0)
        self.play(data, 0, 2)
        data["next"] = "human"
        data["status"] = "user_won"
        data["outcome"] = "user_won"
        data["finished"] = True
        data["end_reason"] = "macro_line"
        before = copy.deepcopy(data)
        for raw in (payload(1, 0), payload(0, 3), "bad payload"):
            turn = self.game.advance(data, raw, self.rng)
            self.assertEqual(data, before)
            self.assertTrue(turn.facts)
            self.assertIn("已经结束", turn.facts)
            self.assertFalse(turn.finished)

    def test_advance_on_a_terminal_but_inconsistent_state_does_not_move(self):
        # status still says playing, but the stones already show a macro win.
        data = self.build([(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1), (2, 2)],
                          [(4, 4)], active=2)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, payload(2, 2), self.rng)
        self.assertEqual(data, before)
        self.assertIn("已经结束", turn.facts)

    def test_broken_boards_are_rejected_without_crashing(self):
        for broken in (None, {}, {"boards": None}, {"boards": []},
                       {"boards": [[0] * 9] * 8}, {"boards": [[0] * 9] * 10},
                       {"boards": [[0] * 8] * 9}, {"boards": [[True] * 9] * 9},
                       {"boards": [[0, 0, 0, 0, 0, 0, 0, 0, 9]] + [[0] * 9] * 8}):
            before = copy.deepcopy(broken)
            turn = self.game.advance(broken, payload(0, 0), self.rng)
            self.assertEqual(broken, before)
            self.assertIsInstance(turn, Turn)
            self.assertIn("缺了一角", turn.facts)
            self.assertFalse(turn.finished)

    def test_active_pointing_to_closed_board_degrades_to_free_choice(self):
        # Corrupt/legacy state: X owns board 0, but active still says 0.
        data = self.build([(0, 0), (0, 1), (0, 2), (7, 7)], [(4, 4)], active=0)
        self.assertEqual(self.game.public(data)["active"], -1)
        before = copy.deepcopy(data)
        turn = self.play(data, 0, 5)  # closed board is still refused
        self.assertEqual(data, before)
        self.assertIn("已经结束", turn.facts)
        turn = self.play(data, 1, 1)  # any open board is allowed
        self.assertFalse(turn.finished)
        self.assertEqual(data["boards"][1][1], X)
        self.assertEqual(data["active"], 1)  # cell 1 -> board 1 is open
        self.assertEqual(data["next"], "ai")

    def test_invalid_active_types_degrade_to_free_choice(self):
        for bad in (99, -5, "4", None, True, 2.0, [2, 2], {}):
            data = self.build([(3, 0)], [(4, 4)], active=bad)
            self.assertEqual(self.game.public(data)["active"], -1)
            turn = self.play(data, 1, 2)
            self.assertFalse(turn.finished, repr(bad))
            self.assertEqual(data["boards"][1][2], X)
            self.assertEqual(data["active"], 2)

    def test_advance_tolerates_minimal_hand_built_state(self):
        # Only boards + next + active; no derived bookkeeping at all.
        boards = [[0] * 9 for _ in range(9)]
        boards[4][4] = X
        data = {"boards": boards, "next": "ai", "active": 4, "pvp": True}
        self.assertFalse(_board_ok(data["boards"]) is False)
        turn = self.play(data, 4, 0)
        self.assertFalse(turn.finished)
        self.assertEqual(data["boards"][4][0], O)
        self.assertEqual(data["active"], 0)
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["recent_moves"][-1], {"board": 4, "cell": 0, "seat": 1, "piece": 2})
        self.assertEqual(data["macro"], [0] * 9)
        self.assertEqual(data["status"], "playing")

    def test_invalid_turn_marker_is_rejected(self):
        data = self.build([(0, 0)], [], active=0)
        data["next"] = "finished"
        self.reject(data, payload(0, 1), "轮到哪一方")
        data["next"] = None
        self.reject(data, payload(0, 1), "轮到哪一方")


# ===========================================================================
# Helpers used by AI and the public projection
# ===========================================================================
class UltimateHelperTests(UltimateMixin, unittest.TestCase):
    def test_make_move_never_mutates_its_inputs(self):
        data = self.build([(2, 0), (2, 1)], [(2, 3)], active=2)
        flat = _flatten(data["boards"])
        macro = list(data["macro"])
        flat_before, macro_before = list(flat), list(macro)
        new_flat, new_macro, new_active, outcome = _make_move(flat, macro, 2, 2, X)
        self.assertEqual(flat, flat_before)
        self.assertEqual(macro, macro_before)
        self.assertIsNot(new_flat, flat)
        self.assertIsNot(new_macro, macro)
        self.assertEqual(new_macro[2], X)
        self.assertEqual(new_active, -1)
        self.assertEqual(outcome, 0)

    def test_make_move_close_semantics(self):
        # winning a local board with cell c: closed board => free choice even if c's board is open.
        flat = _flatten(self.build([(0, 0), (0, 1), (5, 5)], [], active=0)["boards"])
        macro = [0] * 9
        nf, nm, na, outcome = _make_move(flat, macro, 0, 3, X)
        self.assertEqual(nm[0], 0)  # 0,1,3 is not a line
        # 0,1,2 completes a line while target board 2 is open -> still free, because board 0 closed.
        flat = _flatten(self.build([(0, 0), (0, 1), (5, 5)], [], active=0)["boards"])
        nf, nm, na, outcome = _make_move(flat, macro, 0, 2, X)
        self.assertEqual(nm[0], X)
        self.assertEqual(na, -1)
        self.assertEqual(outcome, 0)
        # board stays open and cell 3 points at open board 3 -> forced board 3.
        flat = _flatten(self.build([(1, 0)], [], active=1)["boards"])
        nf, nm, na, outcome = _make_move(flat, macro, 1, 3, X)
        self.assertEqual(na, 3)

    def test_helper_predicates(self):
        data = self.build([(0, 0), (0, 1)], [], active=0)
        flat = _flatten(data["boards"])
        self.assertTrue(_has_local_win(flat, 0, X))
        self.assertFalse(_has_local_win(flat, 0, O))
        self.assertTrue(_macro_completes([X, X, 0, 0, 0, 0, 0, 0, 0], 2, X))
        self.assertFalse(_macro_completes([X, X, 0, 0, 0, 0, 0, 0, 0], 2, O))
        self.assertTrue(_macro_completes([X, 0, 0, X, 0, 0, 0, 0, 0], 6, X))
        self.assertTrue(_immediate_macro_win(
            _flatten(self.build([(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1)],
                                [], active=2)["boards"]),
            [X, X, 0, 0, 0, 0, 0, 0, 0], 2, X))
        self.assertFalse(_immediate_macro_win(
            _flatten(self.build([(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1)],
                                [], active=2)["boards"]),
            [X, X, 0, 0, 0, 0, 0, 0, 0], 3, X))

    def test_normalize_active_and_legal_helpers(self):
        data = self.build([(0, 0), (0, 1), (0, 2), (4, 4)], [], active=4)
        flat = _flatten(data["boards"])
        macro = data["macro"]
        self.assertEqual(_normalize_active(flat, macro, 4), 4)
        self.assertEqual(_normalize_active(flat, macro, 0), -1)
        self.assertEqual(_normalize_active(flat, macro, -1), -1)
        pairs = _legal_move_pairs(flat, macro, 4)
        self.assertEqual(len(pairs), 8)
        self.assertTrue(all(b == 4 for b, _ in pairs))
        all_pairs = _legal_move_pairs(flat, macro, -1)
        self.assertEqual(len(all_pairs), 8 * 9 - 1)
        self.assertNotIn((0, 0), all_pairs)
        self.assertNotIn((0, 5), all_pairs)
        self.assertIn((4, 5), all_pairs)

    def test_clean_move_whitelist(self):
        self.assertEqual(_clean_move({"board": 2, "cell": 3, "seat": 1, "piece": 2}),
                         {"board": 2, "cell": 3, "seat": 1, "piece": 2})
        self.assertEqual(_clean_move({"board": 2, "cell": 3, "piece": 1}),
                         {"board": 2, "cell": 3, "seat": 0, "piece": 1})
        self.assertEqual(_clean_move({"board": 2, "cell": 3, "seat": 0, "piece": 2}),
                         {"board": 2, "cell": 3, "seat": 0, "piece": 1})
        for bad in (None, "x", [], {}, {"board": 9, "cell": 0, "seat": 0},
                    {"board": 0, "cell": -1, "seat": 0}, {"board": 0, "cell": 0, "seat": 2},
                    {"board": "0", "cell": 0, "seat": 0}, {"board": 0, "cell": 0, "seat": True}):
            self.assertIsNone(_clean_move(bad), repr(bad))

    def test_safe_boards_defensive(self):
        self.assertTrue(_board_ok(_safe_boards(None)))
        self.assertTrue(_board_ok(_safe_boards({"x": 1})))
        cleaned = _safe_boards([[1, 2, 3, "x", None, True, 2, 1]] + [[2] * 9] * 10)
        self.assertEqual(len(cleaned), 9)
        self.assertEqual(cleaned[0], [1, 2, 0, 0, 0, 0, 2, 1, 0])
        self.assertEqual(len(cleaned[8]), 9)
        self.assertEqual(_safe_boards("nope"), [[0] * 9 for _ in range(9)])


# ===========================================================================
# AI: tactics, legality, budget, purity
# ===========================================================================
class UltimateAITests(UltimateMixin, unittest.IsolatedAsyncioTestCase):
    def ai_move(self, data, **kwargs):
        flat = _flatten(data["boards"])
        macro = _derive_macro(flat)[0]
        active = _normalize_active(flat, macro, data.get("active"))
        return choose_move(flat, macro, active, O if data.get("next") == "ai" else X, **kwargs)

    def test_signature_only_takes_public_position(self):
        params = list(inspect.signature(choose_move).parameters)
        self.assertEqual(params[:4], ["flat", "macro", "active", "side"])
        self.assertEqual(params[4:], ["time_limit", "node_limit", "max_depth", "rng"])
        self.assertNotIn("data", params)
        self.assertNotIn("secret", " ".join(params))

    def test_ai_takes_an_immediate_macro_win(self):
        data = self.immediate_win_for_o()
        self.assertTrue(_immediate_macro_win(_flatten(data["boards"]), data["macro"], 2, O))
        move = self.ai_move(data, time_limit=0.42)
        self.assertEqual(move, (2, 2))
        # Even with a one-node budget the immediate win is found.
        self.assertEqual(self.ai_move(data, time_limit=0.01, node_limit=1, max_depth=1), (2, 2))

    def test_ai_blocks_the_only_saving_move(self):
        data = self.must_block_for_o()
        # Proof that (2,2) is the only move that avoids an immediate X macro win.
        flat = _flatten(data["boards"])
        for cell in (4, 5, 7, 8):
            nf, nm, na, outcome = _make_move(flat, data["macro"], 2, cell, O)
            self.assertTrue(_immediate_macro_win(nf, nm, na, X), cell)
        nf, nm, na, _ = _make_move(flat, data["macro"], 2, 2, O)
        self.assertFalse(_immediate_macro_win(nf, nm, na, X))
        self.assertEqual(self.ai_move(data, time_limit=0.42), (2, 2))

    def test_ai_does_not_gift_the_opponent_a_macro_win(self):
        data = self.gift_trap_for_o()
        flat = _flatten(data["boards"])
        bad_cells = []
        for cell in range(9):
            if flat[4 * 9 + cell] != 0:
                continue
            nf, nm, na, _ = _make_move(flat, data["macro"], 4, cell, O)
            if _immediate_macro_win(nf, nm, na, X):
                bad_cells.append(cell)
        # cell 0 is already occupied by X in the fixture, so the losing cells are 1 and 2.
        self.assertEqual(bad_cells, [1, 2])
        move = self.ai_move(data, time_limit=0.42)
        self.assertIsNotNone(move)
        self.assertEqual(move[0], 4)
        self.assertNotIn(move[1], bad_cells, "O must not hand X board 2 or a free choice")
        nf, nm, na, _ = _make_move(flat, data["macro"], move[0], move[1], O)
        self.assertFalse(_immediate_macro_win(nf, nm, na, X))
        self.assertEqual(na, move[1])  # an open board, not a closed one

    def test_ai_takes_a_local_win(self):
        x = [(2, 8), (0, 4), (1, 4), (4, 4), (3, 4), (5, 4)]
        o = [(2, 0), (2, 1)]
        data = self.build(x, o, active=2, next_side="ai")
        move = self.ai_move(data, time_limit=0.42)
        self.assertEqual(move, (2, 2))
        self.assertTrue(uttt._local_win_at(_flatten(data["boards"]), 2, 2, O))

    def test_ai_prefers_centre_on_an_empty_board(self):
        data = self.build([], [], active=-1, next_side="ai")
        self.assertEqual(self.ai_move(data, time_limit=0.42), (4, 4))
        data["next"] = "human"
        self.assertEqual(self.ai_move(data, time_limit=0.42), (4, 4))

    def test_ai_is_deterministic_without_rng(self):
        data = self.build([(0, 0), (0, 1)], [(4, 4), (5, 5)], active=0, next_side="ai")
        first = self.ai_move(data, time_limit=0.42)
        for _ in range(2):
            self.assertEqual(self.ai_move(data, time_limit=0.42), first)
        seeded = [choose_move(_flatten(data["boards"]), data["macro"], data["active"], O,
                              time_limit=0.05, node_limit=3000, rng=random.Random(5)) for _ in range(2)]
        self.assertEqual(seeded[0], seeded[1])

    def test_choose_move_is_pure_and_never_returns_illegal(self):
        x, o = drawn_cells()
        # Build a mid-game position by playing a handful of moves naturally.
        data = self.game.start({}, random.Random(7))
        for i in range(10):
            if data.get("finished"):
                break
            if data["next"] == "human":
                b, c = self.first_legal(data, index=i * 13 + 1)
                self.play(data, b, c)
            else:
                move = self.ai_move(data, time_limit=0.1, node_limit=5000)
                self.assertIsNotNone(move)
                self.play(data, *move)
        flat = _flatten(data["boards"])
        macro = _derive_macro(flat)[0]
        active = _normalize_active(flat, macro, data.get("active"))
        side = O if data["next"] == "ai" else X
        flat_before, macro_before = list(flat), list(macro)
        move = choose_move(flat, macro, active, side, time_limit=0.42)
        self.assertEqual(flat, flat_before)
        self.assertEqual(macro, macro_before)
        self.assertIn(move, _legal_move_pairs(flat, macro, active))

    def test_ai_returns_none_when_no_legal_move(self):
        flat, macro = _flatten(self.build([], [])["boards"]), [DRAW] * 9
        self.assertIsNone(choose_move(flat, macro, -1, O, time_limit=0.05, node_limit=100))

    def test_ai_respects_tiny_budgets(self):
        data = self.build([(0, 0), (0, 1), (4, 4), (4, 5)], [(8, 8), (8, 7)], active=0, next_side="ai")
        flat = _flatten(data["boards"])
        macro = data["macro"]
        for kwargs in ({"time_limit": 0.02, "node_limit": 25, "max_depth": 4},
                       {"time_limit": 0.05, "node_limit": 300, "max_depth": 2},
                       {"time_limit": 0.3, "node_limit": 10, "max_depth": 5}):
            started = time.monotonic()
            move = choose_move(flat, macro, data["active"], O, **kwargs)
            elapsed = time.monotonic() - started
            self.assertIn(move, _legal_move_pairs(flat, macro, data["active"]))
            self.assertLess(elapsed, 0.5, kwargs)
        self.assertIsNotNone(choose_move(flat, macro, data["active"], O, time_limit=0.08, node_limit=50))

    def test_default_budget_is_fast_and_legal_on_sampled_positions(self):
        data = self.game.start({}, random.Random(11))
        positions = []
        for i in range(28):
            if data.get("finished"):
                break
            if data["next"] == "human":
                b, c = self.first_legal(data, index=i * 17 + 4)
                self.play(data, b, c)
            else:
                flat = _flatten(data["boards"])
                macro = _derive_macro(flat)[0]
                active = _normalize_active(flat, macro, data["active"])
                positions.append((flat, macro, active))
                move = choose_move(flat, macro, active, O, time_limit=0.12, node_limit=6000)
                self.assertIsNotNone(move)
                self.assertIn(move, _legal_move_pairs(flat, macro, active))
                self.play(data, *move)
        self.assertGreaterEqual(len(positions), 6)
        times = []
        for flat, macro, active in positions[:6]:
            started = time.monotonic()
            move = choose_move(flat, macro, active, O, time_limit=0.42, node_limit=24000, max_depth=5)
            elapsed = time.monotonic() - started
            times.append(elapsed)
            self.assertIn(move, _legal_move_pairs(flat, macro, active))
            self.assertLess(elapsed, 1.0, "AI hard cap must stay under one second")
        self.assertLess(sum(times) / len(times), 0.6, times)

    async def test_ai_turn_plays_a_legal_o_stone(self):
        data = self.game.start({}, random.Random(1))
        data["boards"][2][4] = X
        data["active"] = 4
        data["next"] = "ai"
        before = copy.deepcopy(data)
        turn = await self.game.ai_turn(data, random.Random(3), None)
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(data["move_count"], 1)
        self.assertEqual(data["last_move"]["seat"], 1)
        self.assertEqual(data["last_move"]["piece"], 2)
        self.assertEqual(data["last_move"]["board"], 4)
        self.assertEqual(data["boards"][4][data["last_move"]["cell"]], O)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["active"], before["active"] if False else data["last_move"]["cell"])
        self.assertTrue(any(pos == data["boards"][4][data["last_move"]["cell"]] for pos in (O,)))
        # O only ever fills one empty cell inside the forced board, X stones untouched.
        self.assertEqual(data["boards"][2][4], X)
        self.assertEqual(sum(1 for b in range(9) for c in range(9) if data["boards"][b][c] == O), 1)
        self.assertIn("我", turn.facts)
        self.assertIn("轮到你", turn.facts)

    async def test_ai_turn_wins_the_macro_and_finishes(self):
        data = self.immediate_win_for_o()
        turn = await self.game.ai_turn(data, random.Random(5), None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["end_reason"], "macro_line")
        self.assertEqual(data["macro_winning_line"], [0, 1, 2])
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["last_move"], {"board": 2, "cell": 2, "seat": 1, "piece": 2})
        self.assertIn("我赢下这局", turn.facts)
        self.assertIn("大局三连", turn.facts)
        self.assertIn("再来一局", turn.facts)

    async def test_ai_turn_refuses_when_not_its_turn_or_when_finished(self):
        data = self.game.start({}, random.Random(1))
        before = copy.deepcopy(data)
        turn = await self.game.ai_turn(data, random.Random(2), None)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("轮到你了", turn.facts)
        data["status"] = "draw"
        data["finished"] = True
        data["next"] = "finished"
        before = copy.deepcopy(data)
        turn = await self.game.ai_turn(data, random.Random(2), None)
        self.assertEqual(data, before)
        self.assertIn("已经结束", turn.facts)
        bad = {"boards": [[0] * 9] * 4}
        before = copy.deepcopy(bad)
        turn = await self.game.ai_turn(bad, random.Random(2), None)
        self.assertEqual(bad, before)
        self.assertIn("缺了一角", turn.facts)

    async def test_ai_turn_is_a_noop_in_pvp(self):
        data = self.pvp([(2, 0)], [(5, 5)], active=2, next_side="ai")
        before = copy.deepcopy(data)
        turn = await self.game.ai_turn(data, random.Random(2), None)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("双人", turn.facts)

    async def test_ai_turn_does_not_read_private_junk(self):
        data = self.immediate_win_for_o()
        junk = copy.deepcopy(data)
        junk.update({"secret": "O will play 2,2", "hidden_answer": [2, 2],
                     "rng_state": [1, 2, 3], "private": {"x": 1}, "best_score": 9999})
        a = await self.game.ai_turn(data, random.Random(1234), None)
        b = await self.game.ai_turn(junk, random.Random(1234), None)
        self.assertEqual(data["boards"], junk["boards"])
        self.assertEqual(data["last_move"], junk["last_move"])
        self.assertEqual(a.facts, b.facts)

    def test_ai_delay_contract(self):
        data = self.game.start({}, random.Random(1))
        self.assertIsNone(self.game.ai_delay(data))
        self.assertTrue(0.42 <= self.game.ai_delay({**data, "next": "ai"}) <= 0.55)
        self.assertIsNone(self.game.ai_delay({**data, "next": "ai", "status": "user_won"}))
        self.assertIsNone(self.game.ai_delay({**data, "next": "ai", "finished": True}))
        self.assertIsNone(self.game.ai_delay({**data, "next": "ai", "pvp": True}))
        self.assertIsNone(self.game.ai_delay({**data, "next": "ai", "pvp": True, "mode": "pvp"}))
        self.assertIsNone(self.game.ai_delay(None))
        self.assertIsNone(self.game.ai_delay({"boards": "bad", "next": "ai"}))
        self.assertEqual(self.game.ai_delay({**data, "next": "ai"}), AI_DELAY)
        self.assertTrue(0.42 <= AI_DELAY <= 0.55)
        self.assertLess(AI_TIME_LIMIT, 0.6)
        self.assertGreater(AI_NODE_LIMIT, 0)
        self.assertGreaterEqual(AI_MAX_DEPTH, 2)


# ===========================================================================
# PvP and party
# ===========================================================================
class UltimatePvpPartyTests(UltimateMixin, unittest.TestCase):
    def test_pvp_start_public_projection(self):
        data = self.game.start({"pvp": True, "seat_names": list(NAMES)}, random.Random(1))
        view = self.game.public(data)
        self.assertTrue(view["pvp"])
        self.assertEqual(view["seat_names"], list(NAMES))
        self.assertEqual(view["active"], -1)
        self.assertEqual(view["next"], "human")
        self.assertEqual(len(view["legal"]), 81)
        self.assertTrue(all(item["seat"] == 0 for item in view["legal"]))
        info = pvp_turn_state(room(), view)
        self.assertEqual(info, {"outcome": "", "terminal": False, "turn_seat": 0, "winner_seat": None})

    def test_pvp_advance_for_both_sides_keeps_seat0_convention(self):
        data = self.pvp()
        self.play(data, 0, 4)  # seat 0 (X) moves
        view = self.game.public(data)
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["active"], 4)
        self.assertTrue(all(item["seat"] == 1 for item in view["legal"]))
        self.assertEqual(pvp_turn_state(room(), view)["turn_seat"], 1)
        self.play(data, 4, 0)  # seat 1 (O) moves, next == "ai"
        view = self.game.public(data)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["active"], 0)
        self.assertEqual(view["move_count"], 2)
        self.assertEqual(data["last_move"], {"board": 4, "cell": 0, "seat": 1, "piece": 2})
        self.assertTrue(all(item["seat"] == 0 for item in view["legal"]))
        self.assertEqual(pvp_turn_state(room(), view)["turn_seat"], 0)

    def test_pvp_outcome_for_x_win_is_user_won(self):
        x = self.owner_boards(X, (0, 1)) + [(2, 0), (2, 1)]
        o = [(2, 8)]
        data = self.pvp(x, o, active=2, next_side="human")
        self.play(data, 2, 2)
        view = self.game.public(data)
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["outcome"], "user_won")
        self.assertIn("阿九", view["seat_names"])
        self.assertIn("已经结束", self.game.advance(data, payload(3, 0), self.rng).facts)
        info = pvp_turn_state(room("ending", "user_won"), view)
        self.assertTrue(info["terminal"])
        self.assertEqual(info["turn_seat"], None)
        self.assertEqual(info["winner_seat"], 0)
        self.assertEqual(info["outcome"], "user_won")

    def test_pvp_outcome_for_o_win_is_bot_won(self):
        o = self.owner_boards(O, (0, 1)) + [(2, 0), (2, 1)]
        x = [(2, 8)]
        data = self.pvp(x, o, active=2, next_side="ai")
        self.play(data, 2, 2)
        view = self.game.public(data)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["outcome"], "bot_won")
        self.assertEqual(data["macro_winning_line"], [0, 1, 2])
        info = pvp_turn_state(room("ending", "bot_won"), view)
        self.assertTrue(info["terminal"])
        self.assertIsNone(info["turn_seat"])
        self.assertEqual(info["winner_seat"], 1)

    def test_pvp_draw_and_stopped_are_terminal_for_the_shell(self):
        x = self.owner_boards(X, (0, 1, 3))
        o = []
        for b in (2, 4, 5, 6, 7):
            x += [(b, c) for c in DRAW_X]
            o += [(b, c) for c in DRAW_O]
        x += [(8, c) for c in DRAW_X if c != 8]
        o += [(8, c) for c in DRAW_O]
        data = self.pvp(x, o, active=8)
        self.play(data, 8, 8)
        view = self.game.public(data)
        self.assertEqual(view["status"], "draw")
        info = pvp_turn_state(room("ending", "draw"), view)
        self.assertTrue(info["terminal"])
        self.assertIsNone(info["turn_seat"])
        self.assertIsNone(info["winner_seat"])
        self.assertEqual(info["outcome"], "draw")
        # stopped also has no turn seat and no winner.
        data2 = self.pvp()
        self.game.abandon(data2)
        view2 = self.game.public(data2)
        info2 = pvp_turn_state(room("finished", "stopped"), view2)
        self.assertTrue(info2["terminal"])
        self.assertIsNone(info2["turn_seat"])
        self.assertIsNone(info2["winner_seat"])
        self.assertEqual(info2["outcome"], "stopped")

    def test_paused_pvp_has_no_turn_seat(self):
        view = self.game.public(self.pvp())
        info = pvp_turn_state(room(phase="paused"), view)
        self.assertIsNone(info["turn_seat"])
        self.assertFalse(info["terminal"])

    def test_party_team_all_play_x_and_ai_answers(self):
        data = self.game.start({}, random.Random(1))  # party rooms have no pvp marker
        self.assertNotIn("pvp", data)
        view = self.game.public(data)
        self.assertNotIn("pvp", view)
        self.assertNotIn("seat_names", view)
        self.assertEqual(view["next"], "human")
        self.play(data, 4, 4)
        self.assertEqual(data["boards"][4][4], X)
        self.assertEqual(data["next"], "ai")
        self.assertIsNotNone(self.game.ai_delay(data))
        self.assertGreater(self.game.ai_delay(data), 0)
        # Any party member acts for the shared X side; there is no second X seat.
        self.assertTrue(all(item["seat"] == 0 for item in self.game.public(self.build([(4, 4)], [], active=4))["legal"]))
        o = asyncio.run(self.game.ai_turn(data, random.Random(5), None))
        self.assertFalse(o.finished)
        self.assertEqual(data["last_move"]["seat"], 1)
        self.assertEqual(data["last_move"]["piece"], 2)
        self.assertEqual(data["last_move"]["board"], 4)  # O must answer inside the forced board 4
        self.assertEqual(data["boards"][4][data["last_move"]["cell"]], O)
        self.assertEqual(data["next"], "human")

    def test_party_concede_is_team_loss(self):
        data = self.game.start({}, random.Random(1))
        self.play(data, 0, 4)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertEqual(data["end_reason"], "resigned")
        self.assertEqual(data["next"], "finished")

    def test_pvp_hint_for_both_seats_is_legal_and_readonly(self):
        data = self.pvp([(0, 0), (0, 1)], [(4, 4)], active=0, next_side="human")
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("提示：阿九", turn.facts)
        self.assertIn("第 1 宫第 3 格", turn.facts)
        data["next"] = "ai"
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("提示：阿宫", turn.facts)
        self.assertIn("第 1 宫第 3 格", turn.facts)
        self.assertTrue(turn.generated)

    def test_pvp_restart_keeps_pvp_marker_and_names(self):
        data = self.pvp(names=(" 阿九 ", "阿宫"))
        self.play(data, 0, 0)
        view = self.game.public(data)
        fresh = self.game.restart({}, random.Random(2), view)
        self.assertTrue(fresh.get("pvp"))
        self.assertEqual(fresh["seat_names"], ["阿九", "阿宫"])
        self.assertEqual(fresh["boards"], [[0] * 9 for _ in range(9)])
        self.assertEqual(fresh["next"], "human")
        self.assertEqual(fresh["active"], -1)
        self.assertEqual(fresh["move_count"], 0)
        self.assertIsNone(fresh["last_move"])
        self.assertEqual(fresh["recent_moves"], [])
        self.assertEqual(fresh["status"], "playing")
        # A solo restart must not inherit PvP routing when the view carries no pvp marker
        # (main.py strips pvp/seat_names from the previous view when opening a solo game).
        solo_view = {k: v for k, v in view.items() if k not in ("pvp", "seat_names")}
        solo = self.game.restart({}, random.Random(2), solo_view)
        self.assertNotIn("pvp", solo)
        self.play(solo, 0, 0)
        self.assertNotIn("pvp", self.game.public(solo))
        # A PvP config with names wins over the previous view's names.
        renamed = self.game.restart({"pvp": True, "seat_names": ["甲", "乙"]}, random.Random(2), view)
        self.assertEqual(renamed["seat_names"], ["甲", "乙"])
        self.assertTrue(renamed["pvp"])

    def test_restart_clears_a_finished_game(self):
        full_x, full_o = drawn_cells()
        data = self.build([(b, c) for b, c in full_x if (b, c) != (8, 8)], list(full_o), active=8)
        self.play(data, 8, 8)
        self.assertEqual(data["status"], "draw")
        view = self.game.public(data)
        fresh = self.game.restart({}, random.Random(3), view)
        self.assertEqual(fresh["status"], "playing")
        self.assertFalse(fresh["finished"])
        self.assertEqual(fresh["outcome"], "")
        self.assertEqual(fresh["end_reason"], "")
        self.assertEqual(fresh["macro"], [0] * 9)
        self.assertEqual(fresh["macro_winning_line"], [])
        self.assertEqual(fresh["local_winning_lines"], [])
        self.assertEqual(fresh["move_count"], 0)
        self.assertEqual(fresh["recent_moves"], [])
        self.assertEqual(fresh["active"], -1)
        self.assertEqual(fresh["next"], "human")
        # junk previous_view values are ignored
        junk = self.game.restart({}, random.Random(3), {"seat_names": "x", "boards": "bad"})
        self.assertNotIn("pvp", junk)
        self.assertEqual(junk["boards"], [[0] * 9 for _ in range(9)])


# ===========================================================================
# Concede / abandon / record_result; hint, scenes and describe_action
# ===========================================================================
class UltimateConcedeAbandonTests(UltimateMixin, unittest.TestCase):
    def test_solo_concede_is_a_counted_loss(self):
        data = self.game.start({}, random.Random(1))
        self.play(data, 0, 0)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertTrue(data["finished"])
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["end_reason"], "resigned")
        self.assertEqual(data["active"], -1)
        self.assertEqual(self.game.public(data)["end_reason"], "resigned")
        self.assertEqual(self.game.public(data)["legal"], [])
        self.assertIn("认输", turn.facts)
        self.assertIn("我收下这一胜", turn.facts)

    def test_solo_concede_after_finish_does_not_rewrite_the_result(self):
        data = self.immediate_win_for_o()
        # O wins the macro via ai_turn; then any concede must keep bot_won.
        data["next"] = "ai"
        self.play(data, 2, 2) if False else None
        data = self.build([(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1)],
                          [(2, 8)], active=2, next_side="human")
        self.play(data, 2, 2)
        self.assertEqual(data["status"], "user_won")
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertEqual(data, before)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("已经结束", turn.facts)
        # A draw is equally protected (all nine boards closed without a macro line).
        full_x, full_o = drawn_cells()
        draw = self.build([(b, c) for b, c in full_x if (b, c) != (8, 8)], list(full_o), active=8)
        self.play(draw, 8, 8)
        self.assertEqual(draw["status"], "draw")
        before = copy.deepcopy(draw)
        turn = self.game.concede(draw)
        self.assertEqual(draw, before)
        self.assertEqual(turn.outcome, "draw")

    def test_solo_abandon_is_stopped_without_a_winner(self):
        data = self.game.start({}, random.Random(1))
        self.play(data, 2, 5)
        turn = self.game.abandon(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["outcome"], "stopped")
        self.assertTrue(data["finished"])
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["end_reason"], "abandoned")
        self.assertEqual(data["active"], -1)
        self.assertEqual(data["boards"][2][5], X)
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["end_reason"], "abandoned")
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["legal"], [])
        self.assertEqual(view["legal_boards"], [])
        self.assertEqual(view["macro_winning_line"], [])
        self.assertEqual(view["outcome"], "stopped")
        self.assertNotIn("赢", view["last_event"])
        self.assertIn("未计入胜负", turn.facts)
        self.assertIn("未计入胜负", view["last_event"])
        # concede after abandon must not turn it into a win/loss.
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertEqual(data, before)
        self.assertEqual(turn.outcome, "stopped")
        self.assertTrue(turn.finished)

    def test_abandon_after_finish_never_overwrites(self):
        data = self.build([(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1)],
                          [(2, 8)], active=2)
        self.play(data, 2, 2)
        before = copy.deepcopy(data)
        turn = self.game.abandon(data)
        self.assertEqual(data, before)
        self.assertEqual(turn.outcome, "user_won")
        self.assertTrue(turn.finished)
        # stopped cannot be overwritten by another abandon either.
        stopped = self.game.start({}, random.Random(1))
        self.game.abandon(stopped)
        before = copy.deepcopy(stopped)
        turn = self.game.abandon(stopped)
        self.assertEqual(stopped, before)
        self.assertEqual(turn.outcome, "stopped")

    def test_abandon_on_broken_state_is_safe(self):
        for bad in (None, {}, {"boards": "x"}):
            turn = self.game.abandon(bad if bad is None else copy.deepcopy(bad))
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "stopped")
            self.assertIn("缺了一角", turn.facts)

    def test_pvp_concede_follows_the_side_to_move(self):
        # X (seat 0) to move resigns -> O (seat 1) wins -> bot_won.
        data = self.pvp([(0, 0)], [(4, 4)], active=4, next_side="human")
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertEqual(data["end_reason"], "resigned")
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["active"], -1)
        self.assertIn(NAMES[0], turn.facts)
        self.assertIn("认输", turn.facts)
        self.assertIn(NAMES[1], turn.facts)
        self.assertIn("拿下", turn.facts)
        self.assertIn("阿宫", turn.facts)
        info = pvp_turn_state(room("ending", "bot_won"), self.game.public(data))
        self.assertEqual(info["winner_seat"], 1)
        self.assertTrue(info["terminal"])
        # O (seat 1) to move resigns -> X (seat 0) wins -> user_won.
        data = self.pvp([(0, 0)], [(4, 4)], active=4, next_side="ai")
        turn = self.game.concede(data)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["end_reason"], "resigned")
        self.assertIn(NAMES[1], turn.facts)
        self.assertIn(NAMES[0], turn.facts)
        info = pvp_turn_state(room("ending", "user_won"), self.game.public(data))
        self.assertEqual(info["winner_seat"], 0)

    def test_pvp_concede_after_macro_win_keeps_the_real_result(self):
        x = self.owner_boards(X, (0, 1)) + [(2, 0), (2, 1)]
        o = [(2, 8)]
        data = self.pvp(x, o, active=2, next_side="human")
        self.play(data, 2, 2)
        self.assertEqual(data["outcome"], "user_won")
        before = copy.deepcopy(data)
        for method in (self.game.concede, self.game.abandon):
            turn = method(data)
            self.assertEqual(data, before)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "user_won")
            self.assertEqual(data["end_reason"], "macro_line")

    def test_pvp_abandon_is_stopped_for_both_seats(self):
        data = self.pvp([(0, 0)], [(4, 4)], active=4, next_side="human")
        turn = self.game.abandon(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["end_reason"], "abandoned")
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["end_reason"], "abandoned")
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["next"], "finished")
        info = pvp_turn_state(room("finished", "stopped"), view)
        self.assertTrue(info["terminal"])
        self.assertIsNone(info["winner_seat"])
        self.assertIsNone(info["turn_seat"])
        self.assertEqual(info["outcome"], "stopped")
        self.assertNotIn("resigned", (view["end_reason"], turn.outcome))

    def test_state_record_result_semantics_for_abandon_and_results(self):
        try:
            from astrbot_plugin_play_together import state as state_mod
        except Exception:  # pragma: no cover - state module always present in the plugin
            self.skipTest("state module unavailable")
        state = state_mod.PlayState()
        target = state_mod.Target()
        room_factory = state_mod.Room

        stopped = room_factory(scope="s", origin="o", game="ultimate_ttt", phase="finished",
                               updated=1, expires=2, player_id="p1", outcome="stopped", mode="solo")
        self.assertFalse(state.record_result(target, stopped))
        self.assertEqual(target.game_records, {})
        self.assertEqual(target.game_history, {})

        won = room_factory(scope="s", origin="o", game="ultimate_ttt", phase="finished",
                           updated=1, expires=2, player_id="p1", outcome="user_won", mode="solo")
        self.assertTrue(state.record_result(target, won))
        self.assertEqual(target.game_records["p1"]["ultimate_ttt"]["wins"], 1)
        self.assertEqual(target.game_records["p1"]["ultimate_ttt"]["played"], 1)
        # A repeated call is not double counted.
        self.assertFalse(state.record_result(target, won))
        self.assertEqual(target.game_records["p1"]["ultimate_ttt"]["played"], 1)

        lost = room_factory(scope="s", origin="o", game="ultimate_ttt", phase="finished",
                            updated=1, expires=2, player_id="p1", outcome="bot_won", mode="solo")
        self.assertTrue(state.record_result(target, lost))
        self.assertEqual(target.game_records["p1"]["ultimate_ttt"]["losses"], 1)

        pvp_room = room_factory(scope="s", origin="o", game="ultimate_ttt", phase="finished",
                                updated=1, expires=2, outcome="user_won", mode="pvp",
                                seats=[{"seat": 0, "player_id": "p1", "name": "A"},
                                       {"seat": 1, "player_id": "p2", "name": "B"}])
        self.assertTrue(state.record_result(target, pvp_room))
        self.assertEqual(target.game_records["p1"]["ultimate_ttt"]["wins"], 2)
        self.assertEqual(target.game_records["p2"]["ultimate_ttt"]["losses"], 1)
        pvp_stopped = room_factory(scope="s", origin="o", game="ultimate_ttt", phase="finished",
                                   updated=1, expires=2, outcome="stopped", mode="pvp",
                                   seats=[{"seat": 0, "player_id": "p3", "name": "A"},
                                          {"seat": 1, "player_id": "p4", "name": "B"}])
        self.assertFalse(state.record_result(target, pvp_stopped))
        self.assertNotIn("p3", target.game_records)

    def test_settle_stopped_room_uses_abandon_hook(self):
        try:
            from astrbot_plugin_play_together import state as state_mod
        except Exception:  # pragma: no cover
            self.skipTest("state module unavailable")
        settle = getattr(state_mod, "_settle_stopped_room", None)
        if settle is None:
            self.skipTest("_settle_stopped_room not available in this state version")
        data = self.game.start({}, random.Random(1))
        self.play(data, 2, 5)
        room_obj = state_mod.Room(scope="s", origin="o", game="ultimate_ttt", phase="playing",
                                  updated=1, expires=2, player_id="p1", data=data, mode="solo")
        settle(room_obj, {"ultimate_ttt": self.game})
        self.assertEqual(room_obj.data["status"], "stopped")
        self.assertEqual(room_obj.data["outcome"], "stopped")
        self.assertEqual(room_obj.data["end_reason"], "abandoned")
        view = self.game.public(room_obj.data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["next"], "finished")
        self.assertNotIn("赢", view["last_event"])


class UltimateHintSceneTests(UltimateMixin, unittest.TestCase):
    def test_hint_is_read_only_and_suggests_a_legal_move(self):
        data = self.game.start({}, random.Random(1))
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertIn("提示：", turn.facts)
        self.assertRegex(turn.facts, r"第 \d 宫第 \d 格")
        self.assertTrue(turn.facts.endswith("。"))
        self.assertEqual(self.game.hint(data).facts, turn.facts)  # deterministic, read-only

    def test_hint_on_a_tactical_position_points_to_the_move(self):
        data = self.must_block_for_o()
        data["next"] = "human"
        # Same position with X to move: the threat cell (2,2) is the winning move.
        turn = self.game.hint(data)
        self.assertIn("第 3 宫第 3 格", turn.facts)
        self.assertIn("提示：", turn.facts)
        flat = _flatten(data["boards"])
        self.assertTrue(_local_win_ok(flat, 2, 2, X))
        before = copy.deepcopy(data)
        self.game.hint(data)
        self.assertEqual(data, before)
        # With X to move in the trap position the suggested move must be legal.
        data = self.gift_trap_for_o()
        data["next"] = "human"
        turn = self.game.hint(data)
        self.assertIn("第 5 宫第 ", turn.facts)

    def test_hint_waits_on_the_ai_turn_and_reports_finished_games(self):
        data = self.game.start({}, random.Random(1))
        data["next"] = "ai"
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("等我把这一手走好", turn.facts)
        finished = self.game.start({}, random.Random(1))
        self.game.abandon(finished)
        before = copy.deepcopy(finished)
        turn = self.game.hint(finished)
        self.assertEqual(finished, before)
        self.assertIn("已经结束", turn.facts)
        self.assertIn("再来一局", turn.facts)
        # A win by macro also reads as finished.
        won = self.build([(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1)],
                         [(2, 8)], active=2)
        self.play(won, 2, 2)
        self.assertIn("已经结束", self.game.hint(won).facts)
        broken = {"boards": "no"}
        self.assertIn("缺了一角", self.game.hint(broken).facts)

    def test_hint_reason_mentions_a_macro_win(self):
        # X to move can complete 0-1-2 by winning board 2 at (2,2).
        data = self.build([(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1)],
                          [(2, 8)], active=2)
        turn = self.game.hint(data)
        self.assertIn("第 3 宫第 3 格", turn.facts)
        self.assertIn("直接赢下整局", turn.facts)

    def test_scene_details_solo(self):
        data = self.game.start({}, random.Random(1))
        opening = self.game.scene_details(self.game.public(data))
        self.assertEqual(opening["status"], "playing")
        self.assertEqual(opening["next"], "human")
        self.assertEqual(opening["move_count"], 0)
        self.assertIn("终极井字棋", opening["summary"])
        self.assertIn("共走了 0 手", opening["summary"])
        self.assertIn("自由选盘", opening["summary"])
        self.assertNotIn("last_move", opening)
        self.play(data, 2, 5)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["move_count"], 1)
        self.assertEqual(details["next"], "ai")
        self.assertEqual(details["active"], 5)
        self.assertIn("必须下第 6 宫", details["summary"])
        self.assertIn("最近一手", details["summary"])
        self.assertIn("第 3 宫第 6 格", details["summary"])
        self.assertEqual(details["last_move"]["board"], 2)
        self.assertEqual(details["last_move"]["cell"], 5)
        self.assertEqual(len(details["recent_moves"]), 1)
        # A finished game reports the result rather than a turn.
        done = self.build([(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1)],
                          [(2, 8)], active=2)
        self.play(done, 2, 2)
        d = self.game.scene_details(self.game.public(done))
        self.assertEqual(d["outcome"], "user_won")
        self.assertEqual(d["next"], "finished")
        self.assertIn("赢下这局", d["summary"])
        self.assertIn("大局三线达成", d["summary"])
        self.assertIn("X 已拿下 3 宫", d["summary"])

    def test_scene_details_draw_stopped_and_pvp(self):
        x = self.owner_boards(X, (0, 1, 3))
        o = []
        for b in (2, 4, 5, 6, 7):
            x += [(b, c) for c in DRAW_X]
            o += [(b, c) for c in DRAW_O]
        x += [(8, c) for c in DRAW_X if c != 8]
        o += [(8, c) for c in DRAW_O]
        data = self.build(x, o, active=8)
        self.play(data, 8, 8)
        d = self.game.scene_details(self.game.public(data))
        self.assertEqual(d["outcome"], "draw")
        self.assertIn("和棋", d["summary"])
        self.assertIn("九宫全部结束", d["summary"])
        stopped = self.game.start({}, random.Random(1))
        self.play(stopped, 0, 0)
        self.game.abandon(stopped)
        d = self.game.scene_details(self.game.public(stopped))
        self.assertEqual(d["outcome"], "stopped")
        self.assertIn("未分胜负", d["summary"])
        self.assertNotIn("赢下这局", d["summary"])
        self.assertIn("已放弃", d["summary"])
        pvp = self.pvp([(0, 0)], [(4, 4)], active=4, next_side="ai")
        d = self.game.scene_details(self.game.public(pvp))
        self.assertTrue(d["pvp"])
        self.assertEqual(d["seat_names"], list(NAMES))
        self.assertIn(NAMES[1], d["summary"])
        self.assertIn("轮到", d["summary"])
        self.assertIn("必须下第 5 宫", d["summary"])
        pvp_won = self.pvp(*self._x_win_fixture(), active=2, next_side="human")
        self.play(pvp_won, 2, 2)
        d = self.game.scene_details(self.game.public(pvp_won))
        self.assertIn(NAMES[0], d["summary"])
        self.assertIn("赢下这局", d["summary"])

    def test_scene_details_is_robust_to_bad_views(self):
        for bad in (None, {}, [], "x", {"status": "weird"}, {"boards": "bad"},
                    {"status": "user_won", "boards": None, "next": "human"},
                    {"status": "user_won", "recent_moves": "bad", "last_move": 5},
                    {"status": "playing", "boards": [[1] * 9] * 9, "active": "x"}):
            details = self.game.scene_details(bad)
            if bad is None or bad == {} or bad == [] or bad == "x":
                self.assertIsNone(details)
            else:
                self.assertIsInstance(details, dict)
                self.assertIsInstance(details["summary"], str)
                self.assertTrue(details["summary"])
                json.dumps(details, ensure_ascii=False)

    def _x_win_fixture(self):
        return (self.owner_boards(X, (0, 1)) + [(2, 0), (2, 1)], [(2, 8)])

    def test_describe_action_solo_and_pvp(self):
        data = self.game.start({}, random.Random(1))
        self.assertIn("你", self.game.describe_action(data, payload(2, 4)))
        self.assertIn("第 3 宫第 5 格", self.game.describe_action(data, payload(2, 4)))
        self.assertIn("没能看懂", self.game.describe_action(data, "bad"))
        self.play(data, 2, 4)
        self.assertIn("已经有棋子", self.game.describe_action(data, payload(2, 4)))
        self.assertIn("我", self.game.describe_action(data, payload(4, 0)))
        self.assertIn("第 5 宫第 1 格", self.game.describe_action(data, payload(4, 0)))
        # Closed board.
        closed = self.build([(0, 0), (0, 1), (0, 2)], [], active=-1)
        self.assertIn("已经结束", self.game.describe_action(closed, payload(0, 5)))
        pvp = self.pvp([(0, 0)], [], active=0, next_side="human")
        self.assertIn(NAMES[0], self.game.describe_action(pvp, payload(0, 1)))
        pvp["next"] = "ai"
        self.assertIn(NAMES[1], self.game.describe_action(pvp, payload(0, 1)))
        self.assertIn("没能看懂", self.game.describe_action(None, "x"))

    def test_hint_only_returns_text(self):
        data = self.must_block_for_o()
        data["next"] = "human"
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertEqual(set(turn.__dict__) - {"companion_line"}, set(Turn("x").__dict__) - {"companion_line"})


def _local_win_ok(flat, board, cell, side):
    """Test helper: does placing *side* at (board, cell) complete a local line?"""
    base = board * 9
    if flat[base + cell] != 0:
        return False
    for line in LINES:
        if cell in line and all(flat[base + i] == side for i in line if i != cell):
            return True
    return False


if __name__ == "__main__":
    unittest.main()
