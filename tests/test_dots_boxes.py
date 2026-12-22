"""点格棋 (Dots and Boxes): rules, projection, AI and the two-seat PvP contract.

Coverage map
------------
* metadata / start state / difficulty switching and restart;
* public allowlist, copies, damaged saves and JSON round-trips;
* payload parsing (canonical + aliases) and rejection of malformed input;
* drawing lines: captures keep the turn, double captures score 2, non-captures
  switch sides, terminal states from both sides and the 4x4 draw;
* bounded local AI: captures first, safe edges, sacrifice search, determinism;
* PvP: neutral opening/instructions/hint/concede, seat names, public flags,
  ai_delay None / ai_turn harmless, per-side outcomes and perspective;
* hint / describe_action / scene_details / concede / event bookkeeping.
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

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astrbot_plugin_play_together.dots_boxes import (  # noqa: E402
    AI_DELAY,
    DEFAULT_DIFFICULTY,
    DIFFICULTIES,
    DIFFICULTY_ORDER,
    NODE_LIMIT,
    PVP_PUBLIC_KEYS,
    SOLO_PUBLIC_KEYS,
    STATUSES,
    DotsBoxesGame,
    parse_command,
)
from astrbot_plugin_play_together.game_api import BOARD_GAMES, Game  # noqa: E402

SEATS = ("阿明", "小月")
NEUTRAL_BANNED = ("伙伴", "AI", "你", "我")
OUTCOMES = ("user_won", "bot_won", "draw")
#: A quiet classic position in which every remaining line gives something away.
#: Greedy capture chains for the 12 legal edges cost the opponent 2, 3 or 6
#: boxes; the alpha-beta sacrifice search must pick one of the 2-box lines.
SACRIFICE_H = [(0, 0), (0, 1), (2, 0), (3, 1), (3, 2)]
SACRIFICE_V = [(0, 0), (0, 2), (0, 3), (1, 0), (1, 2), (1, 3), (2, 0), (2, 2)]


# --------------------------------------------------------------- test helpers
def assert_neutral(case, text):
    """PvP narration is a neutral table report: no solo role-play wording."""
    for phrase in NEUTRAL_BANNED:
        case.assertNotIn(phrase, text, f"PvP 文本不应出现「{phrase}」: {text}")


def all_edges(size):
    for r in range(size + 1):
        for c in range(size):
            yield (r, c, "h")
    for r in range(size):
        for c in range(size + 1):
            yield (r, c, "v")


def box_edges(r, c):
    return [(r, c, "h"), (r + 1, c, "h"), (r, c, "v"), (r, c + 1, "v")]


def adjacent_boxes(size, r, c, direction):
    if direction == "h":
        return [(br, c) for br in (r - 1, r) if 0 <= br < size]
    return [(r, bc) for bc in (c - 1, c) if 0 <= bc < size]


def set_edges(data, edges, mark=1):
    for r, c, direction in edges:
        (data["h_edges"] if direction == "h" else data["v_edges"])[r][c] = mark


def box_count(data, r, c):
    h, v = data["h_edges"], data["v_edges"]
    return ((1 if h[r][c] else 0) + (1 if h[r + 1][c] else 0)
            + (1 if v[r][c] else 0) + (1 if v[r][c + 1] else 0))


def sync(data):
    """Recompute derived private fields for manually built fixtures."""
    size = data["size"]
    owners = data["owners"]
    human = sum(1 for line in owners for value in line if value == 1)
    ai = sum(1 for line in owners for value in line if value == 2)
    data["scores"] = {"human": human, "ai": ai}
    data["seat_scores"] = [human, ai]
    data["boxes"] = [{"row": r, "col": c, "owner": owners[r][c]}
                     for r in range(size) for c in range(size)]
    return data


def claim_box(data, r, c, player):
    """Draw all four edges of a box and give it to *player* (fixture helper)."""
    set_edges(data, box_edges(r, c), player)
    data["owners"][r][c] = player
    sync(data)


def carve_box(data, r, c, missing, mark=1):
    """Draw three edges of a box, leaving *missing* undrawn and unowned."""
    for edge in box_edges(r, c):
        if edge != missing:
            set_edges(data, [edge], mark)


def greedy_gain_after(data, move):
    """Boxes the next player can greedily take after *move* (always capture)."""
    size = data["size"]
    h = [line[:] for line in data["h_edges"]]
    v = [line[:] for line in data["v_edges"]]
    r, c, direction = move
    (h if direction == "h" else v)[r][c] = 1
    taken = 0
    while True:
        best = None
        best_gain = 0
        for er, ec, ed in all_edges(size):
            if (h if ed == "h" else v)[er][ec]:
                continue
            gain = 0
            for br, bc in adjacent_boxes(size, er, ec, ed):
                count = ((1 if h[br][bc] else 0) + (1 if h[br + 1][bc] else 0)
                         + (1 if v[br][bc] else 0) + (1 if v[br][bc + 1] else 0))
                if count == 3:
                    gain += 1
            if gain > best_gain:
                best_gain, best = gain, (er, ec, ed)
        if best is None:
            break
        er, ec, ed = best
        (h if ed == "h" else v)[er][ec] = 1
        taken += best_gain
    return taken


def hint_edge(text):
    """Extract the recommended edge from a hint sentence."""
    match = re.search(r"第 (\d+) 行第 (\d+) 列的点(向右|向下)", text)
    if not match:
        return None
    return (int(match.group(1)) - 1, int(match.group(2)) - 1,
            "h" if match.group(3) == "向右" else "v")


def assert_marked(test, data, move):
    r, c, direction = move
    if direction == "h":
        test.assertNotEqual(data["h_edges"][r][c], 0)
    else:
        test.assertNotEqual(data["v_edges"][r][c], 0)


class DotsBoxesBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.game = DotsBoxesGame()
        self.rng = random.Random(20261222)

    # ------------------------------------------------------------------ setups
    def solo(self, difficulty="classic"):
        return self.game.start({"difficulty": difficulty}, random.Random(1))

    def pvp(self, difficulty="classic", names=SEATS):
        data = self.game.start({"difficulty": difficulty}, random.Random(1))
        data["pvp"] = True
        data["seat_names"] = list(names)
        return data

    def act(self, data, row, col, direction):
        return self.game.advance(data, {"row": row, "col": col, "dir": direction},
                                 random.Random(1))

    def endgame(self, difficulty, last_box, missing, claims, next_side="human",
                pvp=False):
        """All boxes except *last_box* are claimed; its three edges are drawn."""
        data = self.pvp(difficulty) if pvp else self.solo(difficulty)
        for (r, c), player in claims.items():
            claim_box(data, r, c, player)
        carve_box(data, last_box[0], last_box[1], missing)
        data["status"] = "playing"
        data["next"] = next_side
        sync(data)
        return data

    def classic_last_box_claims(self):
        """Eight of nine classic boxes: 4 for human, 4 for AI (last is (2,2))."""
        others = [box for box in ((r, c) for r in range(3) for c in range(3))
                  if box != (2, 2)]
        claims = {box: 1 for box in others[:4]}
        claims.update({box: 2 for box in others[4:]})
        return claims

    def expert_last_box_claims(self, human_count):
        """Fifteen of sixteen expert boxes; last is (3,3)."""
        others = [box for box in ((r, c) for r in range(4) for c in range(4))
                  if box != (3, 3)]
        claims = {box: 1 for box in others[:human_count]}
        claims.update({box: 2 for box in others[human_count:]})
        return claims

    def assert_pvp_flags(self, data, names=SEATS):
        self.assertIs(data.get("pvp"), True)
        self.assertEqual(data.get("seat_names"), list(names))


# ===========================================================================
class DotsBoxesMetadataTests(DotsBoxesBase):
    def test_contract_metadata_and_aliases(self):
        game = self.game
        self.assertIsInstance(game, Game)
        self.assertEqual(game.name, "点格棋")
        self.assertEqual(game.short_name, "点格棋")
        self.assertEqual(game.category, BOARD_GAMES)
        self.assertEqual(game.web_script, "games/dots-boxes.js")
        self.assertEqual(game.icon, "格")
        self.assertEqual(len(game.icon), 1)
        self.assertIn("3–8", game.duration)
        required = {"点格棋", "dots and boxes", "dots boxes", "dotsboxes",
                    "围格棋", "画线围格"}
        self.assertTrue(required.issubset(set(game.aliases)))
        self.assertTrue(game.description.strip())
        self.assertEqual(set(game.player_roles), {"human", "ai"})
        self.assertTrue(game.companion_speech)

    def test_controls_quick_messages_and_speech(self):
        solo = self.solo()
        pvp = self.pvp()
        self.assertEqual(self.game.controls(solo), {
            "type": "custom", "again_label": "再来一局", "concede_label": "结束本局",
        })
        self.assertEqual(self.game.controls(pvp), {
            "type": "custom", "again_label": "再来一局", "concede_label": "认输",
        })
        self.assertGreaterEqual(len(self.game.quick_messages), 2)
        for pair in self.game.quick_messages:
            self.assertEqual(len(pair), 2)
            self.assertTrue(all(isinstance(item, str) and item.strip() for item in pair))

    def test_start_classic_shape(self):
        data = self.solo()
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual(data["size"], 3)
        self.assertEqual(len(data["h_edges"]), 4)
        self.assertTrue(all(len(row) == 3 for row in data["h_edges"]))
        self.assertEqual(len(data["v_edges"]), 3)
        self.assertTrue(all(len(row) == 4 for row in data["v_edges"]))
        self.assertEqual(data["owners"], [[0] * 3 for _ in range(3)])
        self.assertEqual(len(data["boxes"]), 9)
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})
        self.assertEqual(data["seat_scores"], [0, 0])
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["moves"], [])
        self.assertIsNone(data["last_move"])
        self.assertEqual(data["event_seq"], 0)
        self.assertEqual(data["last_event"], {
            "seq": 0, "type": "start", "difficulty": "classic", "size": 3,
        })
        self.assertNotIn("pvp", data)
        self.assertNotIn("seat_names", data)
        edge_total = sum(1 for row in data["h_edges"] for v in row if v)
        edge_total += sum(1 for row in data["v_edges"] for v in row if v)
        self.assertEqual(edge_total, 0)
        self.assertEqual(len(list(all_edges(3))), 24)

    def test_start_expert_shape(self):
        data = self.solo("expert")
        self.assertEqual(data["difficulty"], "expert")
        self.assertEqual(data["size"], 4)
        self.assertEqual(len(data["h_edges"]), 5)
        self.assertTrue(all(len(row) == 4 for row in data["h_edges"]))
        self.assertEqual(len(data["v_edges"]), 4)
        self.assertTrue(all(len(row) == 5 for row in data["v_edges"]))
        self.assertEqual(len(data["owners"]), 4)
        self.assertEqual(len(data["boxes"]), 16)
        self.assertEqual(len(list(all_edges(4))), 40)
        self.assertEqual(DIFFICULTIES["expert"]["boxes"], 16)
        self.assertEqual(DIFFICULTIES["classic"]["boxes"], 9)

    def test_start_config_difficulty_and_aliases(self):
        game = self.game
        cases = [
            ({"dots_boxes_difficulty": "expert"}, "expert"),
            ({"dots_boxes_level": "3x3"}, "classic"),
            ({"difficulty": "challenge"}, "expert"),
            ({"level": "4x4"}, "expert"),
            ({"difficulty": "easy"}, "classic"),
            ({"difficulty": "经典"}, "classic"),
            ({"difficulty": "挑战"}, "expert"),
            ({"difficulty": "nightmare"}, "classic"),
            ({"difficulty": None}, "classic"),
            ({}, "classic"),
            (None, "classic"),
        ]
        for config, expected in cases:
            with self.subTest(config=config):
                self.assertEqual(game.start(config, random.Random(1))["difficulty"], expected)
        self.assertEqual(DEFAULT_DIFFICULTY, "classic")
        self.assertEqual(DIFFICULTY_ORDER, ("classic", "expert"))
        # dtart is deterministic and ignores rng state.
        first = game.start({}, random.Random(1))
        second = game.start({}, random.Random(999))
        self.assertEqual(first, second)

    def test_start_accepts_pvp_metadata_and_cleans_names(self):
        data = self.game.start({"pvp": True, "seat_names": ["  阿明  ", "小月", "多余"]},
                               random.Random(1))
        self.assertIs(data["pvp"], True)
        self.assertEqual(data["seat_names"], ["阿明", "小月"])
        blank = self.game.start({"pvp": True, "seat_names": ["", None]}, random.Random(1))
        self.assertIs(blank["pvp"], True)
        self.assertNotIn("seat_names", blank)
        solo = self.game.start({"seat_names": ["甲", "乙"]}, random.Random(1))
        self.assertNotIn("pvp", solo)
        self.assertNotIn("seat_names", solo)

    def test_start_returns_independent_fresh_state(self):
        first = self.solo()
        second = self.solo()
        first["h_edges"][0][0] = 1
        first["owners"][0][0] = 1
        first["moves"].append({"row": 0, "col": 0, "dir": "h"})
        self.assertEqual(second["h_edges"][0][0], 0)
        self.assertEqual(second["owners"][0][0], 0)
        self.assertEqual(second["moves"], [])


class DotsBoxesPublicTests(DotsBoxesBase):
    def test_public_initial_allowlist_and_shapes(self):
        game, data = self.game, self.solo()
        view = game.public(data)
        self.assertEqual(set(view), set(SOLO_PUBLIC_KEYS))
        self.assertEqual(view["size"], 3)
        self.assertEqual((view["box_rows"], view["box_cols"]), (3, 3))
        self.assertEqual((view["dot_rows"], view["dot_cols"]), (4, 4))
        self.assertEqual(view["difficulty"], "classic")
        self.assertEqual(view["difficulty_name"], "经典 3×3")
        self.assertEqual(view["h"], [[0] * 3 for _ in range(4)])
        self.assertEqual(view["v"], [[0] * 4 for _ in range(3)])
        self.assertEqual(view["owners"], [[0] * 3 for _ in range(3)])
        self.assertEqual(len(view["boxes"]), 9)
        self.assertEqual(view["boxes"][0], {"row": 0, "col": 0, "owner": 0})
        self.assertEqual(view["scores"], {"human": 0, "ai": 0})
        self.assertEqual(view["box_total"], 9)
        self.assertEqual(view["boxes_claimed"], 0)
        self.assertEqual(view["boxes_left"], 9)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["turn"], "human")
        self.assertEqual(view["move_count"], 0)
        self.assertEqual(view["status"], "ready")
        self.assertIs(view["finished"], False)
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["moves"], [])
        self.assertIsNone(view["last_move"])
        self.assertEqual(view["last_event"], {
            "seq": 0, "type": "start", "difficulty": "classic", "size": 3,
        })
        self.assertEqual(view["rules"], game.instructions(data))
        self.assertIn("你（金线）", view["coordinates"])
        self.assertIn("伙伴（墨绿线）", view["coordinates"])
        serialized = json.dumps(view, ensure_ascii=False)
        self.assertIn("点格棋", serialized)

    def test_public_never_leaks_private_state_and_returns_copies(self):
        game, data = self.game, self.solo()
        data["ai_debug"] = {"nodes": 2600, "search": "secret-minimax-tree", "seed": 987654}
        data["secret_seed"] = 987654
        data["oracle"] = "hidden-answer"
        self.act(data, 0, 0, "h")
        before = copy.deepcopy(data)
        view = game.public(data)
        self.assertEqual(set(view), set(SOLO_PUBLIC_KEYS))
        serialized = json.dumps(view, ensure_ascii=False)
        for leaked in ("ai_debug", "secret-minimax-tree", "987654", "oracle",
                       "hidden-answer", "secret_seed"):
            self.assertNotIn(leaked, serialized)
        # Mutating any nested copy never touches the private state.
        view["h"][0][0] = 99
        view["h_edges"][0][0] = 99
        view["v"][0][0] = 99
        view["owners"][0][0] = 2
        view["boxes"][0]["owner"] = 2
        view["scores"]["human"] = 99
        view["seat_scores"] = [99, 99] if "seat_scores" in view else None
        view["moves"][0]["row"] = 99
        view["moves"][-1]["boxes"].append([2, 2])
        view["difficulties"][0]["size"] = 99
        view["rules"] = "tampered"
        self.assertEqual(data, before)
        self.assertEqual(game.public(data, viewer="ai"), game.public(data, viewer="human"))

    def test_public_after_single_capture(self):
        game, data = self.game, self.solo()
        carve_box(data, 0, 0, missing=(1, 0, "h"))
        data["status"] = "playing"
        turn = self.act(data, 1, 0, "h")
        self.assertFalse(turn.finished)
        self.assertEqual(data["h_edges"][1][0], 1)
        self.assertEqual(data["owners"][0][0], 1)
        view = game.public(data)
        self.assertEqual(view["owners"][0][0], 1)
        self.assertEqual(view["boxes"][0], {"row": 0, "col": 0, "owner": 1})
        self.assertEqual(view["scores"], {"human": 1, "ai": 0})
        self.assertEqual(view["boxes_claimed"], 1)
        self.assertEqual(view["boxes_left"], 8)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["turn"], "human")
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["move_count"], 1)
        last = view["last_move"]
        self.assertEqual((last["row"], last["col"], last["dir"]), (1, 0, "h"))
        self.assertEqual(last["player"], 1)
        self.assertEqual(last["seat"], 0)
        self.assertEqual(last["boxes"], [[0, 0]])
        self.assertEqual(last["scored"], 1)
        self.assertIs(last["bonus"], True)
        self.assertEqual(view["moves"][0], last)
        self.assertEqual(view["last_event"]["type"], "line")
        self.assertEqual(view["last_event"]["scored"], 1)
        self.assertEqual(view["last_event"]["seat"], 0)
        self.assertEqual(view["last_event"]["boxes"], [[0, 0]])
        self.assertEqual(view["last_event"]["outcome"], "")
        self.assertEqual(view["h"], data["h_edges"])
        self.assertEqual(view["v"], data["v_edges"])
        self.assertEqual(view["h_edges"], data["h_edges"])
        self.assertEqual(view["v_edges"], data["v_edges"])
        self.assertIsNot(view["h"], data["h_edges"])

    def test_public_boxes_stay_in_sync_with_owners(self):
        game, data = self.game, self.solo("expert")
        claim_box(data, 0, 0, 1)
        claim_box(data, 2, 3, 2)
        claim_box(data, 1, 1, 1)
        view = game.public(data)
        self.assertEqual(view["boxes_claimed"], 3)
        self.assertEqual(view["boxes_left"], 13)
        self.assertEqual(view["scores"], {"human": 2, "ai": 1})
        self.assertEqual(view["boxes"][0], {"row": 0, "col": 0, "owner": 1})
        self.assertEqual(view["boxes"][2 * 4 + 3], {"row": 2, "col": 3, "owner": 2})
        self.assertEqual(view["boxes"][1 * 4 + 1], {"row": 1, "col": 1, "owner": 1})
        self.assertEqual([box["owner"] for box in view["boxes"]],
                         [owners for line in view["owners"] for owners in line])

    def test_public_damaged_state_is_safe(self):
        game = self.game
        cases = [
            None, [], "oops", 7,
            {},
            {"difficulty": "bogus", "h_edges": "x", "v_edges": [[1]], "owners": 5,
             "moves": "nope", "status": "weird", "next": "nobody", "last_event": 42,
             "last_move": {"row": "x"}, "seat_names": "not-a-list"},
            {"difficulty": "expert", "h_edges": [[9, -1]], "v_edges": [None],
             "owners": [[True, 3]], "moves": [None, 1, "x"], "status": None,
             "last_event": {"type": "bogus", "seq": -1, "boxes": [[-1, 0], ["a", 1]]}},
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                view = game.public(raw)
                self.assertEqual(set(view), set(SOLO_PUBLIC_KEYS))
                self.assertIn(view["status"], STATUSES)
                self.assertIn(view["next"], ("human", "ai"))
                self.assertIn(view["size"], (3, 4))
                self.assertEqual(len(view["owners"]), view["size"])
                self.assertIsInstance(view["boxes_claimed"], int)
                json.dumps(view, ensure_ascii=False)
        # Malformed moves are filtered out, valid ones survive.
        data = self.solo()
        data["moves"] = [
            None, 1,
            {"row": 9, "col": 0, "dir": "h", "player": 1},
            {"row": 0, "col": 0, "dir": "h", "player": 3},
            {"row": 0, "col": 0, "dir": "h", "player": 1, "boxes": [[9, 9], [0, 0]]},
        ]
        view = game.public(data)
        self.assertEqual(len(view["moves"]), 1)
        self.assertEqual(view["moves"][0]["boxes"], [[0, 0]])
        self.assertEqual(view["moves"][0]["player"], 1)
        self.assertEqual(view["moves"][0]["seat"], 0)
        self.assertEqual(view["move_count"], 1)

    def test_public_repairs_bad_status_and_next(self):
        game = self.game
        data = self.solo()
        set_edges(data, [(0, 0, "h")], 1)
        data["status"] = "playing"
        data["next"] = "nobody"
        view = game.public(data)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["status"], "playing")
        # Unknown status + a recorded move reads as an active game.
        data["status"] = "banana"
        data["moves"] = [{"seq": 1, "player": 1, "seat": 0, "row": 0, "col": 0,
                          "dir": "h", "boxes": [], "scored": 0, "bonus": False}]
        self.assertEqual(game.public(data)["status"], "playing")
        # A claimed board is terminal even when a stale "playing" was saved.
        full = self.solo("expert")
        for r in range(4):
            for c in range(4):
                claim_box(full, r, c, 1 if (r + c) % 2 == 0 else 2)
        full["status"] = "playing"
        view = game.public(full)
        self.assertEqual(view["status"], "draw")
        self.assertEqual(view["outcome"], "draw")
        self.assertIs(view["finished"], True)
        self.assertEqual(view["seat_scores"] if "seat_scores" in view else None, None)
        classic_full = self.solo()
        for r in range(3):
            for c in range(3):
                claim_box(classic_full, r, c, 1 if (r + c) % 2 == 0 else 2)
        classic_full["status"] = "playing"
        view = game.public(classic_full)
        self.assertEqual(view["status"], "user_won")
        self.assertTrue(view["finished"])
        self.assertEqual(view["outcome"], "user_won")
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["scores"], {"human": 5, "ai": 4})

    def test_public_pvp_keys_and_seat_scores(self):
        game, data = self.game, self.pvp()
        view = game.public(data)
        self.assertEqual(set(view), set(PVP_PUBLIC_KEYS))
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], list(SEATS))
        self.assertEqual(view["seat_scores"], [0, 0])
        self.assertEqual(view["scores"], {"human": 0, "ai": 0})
        self.assertNotIn("pvp", SOLO_PUBLIC_KEYS)
        self.assertEqual(set(PVP_PUBLIC_KEYS) - set(SOLO_PUBLIC_KEYS),
                         {"pvp", "seat_names", "seat_scores"})
        carve_box(data, 0, 0, missing=(1, 0, "h"))
        data["status"] = "playing"
        data["next"] = "ai"
        game.advance(data, {"row": 1, "col": 0, "dir": "h"}, random.Random(1))
        view = game.public(data)
        self.assertEqual(view["scores"], {"human": 0, "ai": 1})
        self.assertEqual(view["seat_scores"], [0, 1])
        json.dumps(view, ensure_ascii=False)
        # Missing seat names fall back to neutral defaults.
        nameless = self.game.start({}, random.Random(1))
        nameless["pvp"] = True
        view = game.public(nameless)
        self.assertEqual(view["seat_names"], ["玩家 1", "玩家 2"])
        self.assertEqual(view["seat_scores"], [0, 0])

    def test_public_solo_has_no_pvp(self):
        view = self.game.public(self.solo())
        for key in ("pvp", "seat_names", "seat_scores"):
            self.assertNotIn(key, view)
        self.assertIn("你（金线）", view["coordinates"])
        self.assertNotIn("席 0", view["coordinates"])
        solo_rules = view["rules"]
        self.assertIn("你执金线先手", solo_rules)
        self.assertIn("伙伴", solo_rules)

    def test_public_difficulties_catalogue(self):
        view = self.game.public(self.solo("expert"))
        self.assertEqual(view["difficulty"], "expert")
        self.assertEqual(view["difficulty_name"], "挑战 4×4")
        entries = view["difficulties"]
        self.assertEqual([entry["key"] for entry in entries], ["classic", "expert"])
        self.assertEqual([entry["size"] for entry in entries], [3, 4])
        self.assertEqual([entry["boxes"] for entry in entries], [9, 16])
        self.assertEqual([entry["edges"] for entry in entries], [24, 40])
        for entry in entries:
            self.assertEqual(entry["name"], entry["label"])
            self.assertTrue(entry["blurb"])
        self.assertIn("挑战 4×4", view["rules"])
        self.assertEqual(view["h"], [[0] * 4 for _ in range(5)])
        self.assertEqual(len(view["v"]), 4)

    def test_public_aliases_equal_and_independent(self):
        view = self.game.public(self.solo())
        self.assertEqual(view["h"], view["h_edges"])
        self.assertEqual(view["v"], view["v_edges"])
        self.assertIsNot(view["h"], view["h_edges"])
        view["h_edges"][0][0] = 2
        self.assertEqual(view["h"][0][0], 0)
        self.assertEqual(view["v"], [[0] * 4 for _ in range(3)])


class DotsBoxesParseTests(unittest.TestCase):
    def test_parse_canonical_forms(self):
        self.assertEqual(parse_command({"row": 2, "col": 3, "dir": "h"}),
                         ("line", (2, 3, "h")))
        self.assertEqual(parse_command({"row": 0, "col": 4, "dir": "v"}),
                         ("line", (0, 4, "v")))
        self.assertEqual(parse_command('{"row": 2, "col": 3, "dir": "h"}'),
                         ("line", (2, 3, "h")))
        self.assertEqual(parse_command('  {"row":0,"col":3,"dir":"v"}  '),
                         ("line", (0, 3, "v")))
        # Negative coordinates parse and are rejected later as out of bounds.
        self.assertEqual(parse_command({"row": -1, "col": 0, "dir": "h"}),
                         ("line", (-1, 0, "h")))

    def test_parse_action_line_alias(self):
        for payload in (
            {"action": "line", "row": 1, "col": 2, "dir": "h"},
            '{"action":"line","row":1,"col":2,"dir":"h"}',
        ):
            with self.subTest(payload=payload):
                self.assertEqual(parse_command(payload), ("line", (1, 2, "h")))
        self.assertEqual(parse_command({"action": "line", "row": 3, "col": 4, "dir": "v"}),
                         ("line", (3, 4, "v")))

    def test_parse_level_command_forms(self):
        for payload in (
            {"action": "level", "value": "expert"},
            {"action": "difficulty", "value": "expert"},
            {"level": "expert"},
            {"difficulty": "expert"},
            '{"action":"level","value":"expert"}',
            '{"level":"expert"}',
        ):
            with self.subTest(payload=payload):
                self.assertEqual(parse_command(payload), ("level", "expert"))
        for alias in ("classic", "3x3", "easy", "3", "经典"):
            self.assertEqual(parse_command({"action": "level", "value": alias}),
                             ("level", alias))
        for alias in ("expert", "4x4", "hard", "challenge", "4", "挑战"):
            self.assertEqual(parse_command({"level": alias}), ("level", alias))

    def test_parse_rejects_bad_payloads(self):
        invalid = [
            None, True, False, 0, 3, 3.5, [], [0, 0, "h"], (), {"edge": [0, 0, "h"]},
            "", "   ", "not json", "{", "[]", "null", "3", '"hello"',
            "x" * 300,
            '{"row":0,"col":0,"dir":"h","pad":"' + "x" * 230 + '"}',
            {}, {"row": 0, "col": 0}, {"row": 0, "col": 0, "dir": "x"},
            {"row": 0, "col": 0, "dir": "H"}, {"row": 0, "col": 0, "dir": None},
            {"row": "0", "col": 0, "dir": "h"}, {"row": 0, "col": "1", "dir": "h"},
            {"row": True, "col": 0, "dir": "h"}, {"row": 0, "col": False, "dir": "h"},
            {"row": 0.0, "col": 0, "dir": "h"}, {"row": 0, "col": 0.5, "dir": "h"},
            {"row": 0, "col": 0, "dir": "h", "extra": 1},
            {"action": "line", "row": 0, "col": 0},
            {"action": "line", "row": 0, "col": 0, "dir": "h", "value": "x"},
            {"action": "skip", "row": 0, "col": 0, "dir": "h"},
            {"action": "line", "row": 0, "col": 0, "dir": "h", "action2": 1},
            {"action": "level"}, {"action": "level", "value": None},
            {"action": "level", "value": 5},
            {"action": "level", "value": "expert", "extra": 1},
            {"action": "dance", "value": "expert"}, {"level": 1}, {"difficulty": []},
            {"level": "expert", "value": "expert"}, {"action": "difficulty"},
            "{\"row\": 0, \"col\": 0}",
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                self.assertIsNone(parse_command(payload))

    def test_parse_does_not_mutate_payload(self):
        payload = {"row": 1, "col": 2, "dir": "h"}
        snapshot = copy.deepcopy(payload)
        parse_command(payload)
        self.assertEqual(payload, snapshot)
        level = {"action": "level", "value": "expert"}
        level_snapshot = copy.deepcopy(level)
        parse_command(level)
        self.assertEqual(level, level_snapshot)


class DotsBoxesRuleTests(DotsBoxesBase):
    def test_first_line_starts_game_and_switches_turn(self):
        data = self.solo()
        before = copy.deepcopy(data)
        turn = self.act(data, 0, 0, "h")
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertIn("你", turn.facts)
        self.assertIn("第 1 行第 1 列的点向右", turn.facts)
        self.assertIn("轮到我想一想", turn.facts)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["h_edges"][0][0], 1)
        self.assertEqual(data["v_edges"], before["v_edges"])
        self.assertEqual(data["owners"], before["owners"])
        self.assertEqual(len(data["moves"]), 1)
        self.assertEqual(data["moves"][0]["player"], 1)
        self.assertEqual(data["moves"][0]["seat"], 0)
        self.assertEqual(data["moves"][0]["boxes"], [])
        self.assertEqual(data["moves"][0]["scored"], 0)
        self.assertEqual(data["last_move"], data["moves"][0])
        self.assertEqual(data["last_event"]["type"], "line")
        self.assertEqual(data["last_event"]["seq"], 1)
        self.assertEqual(data["event_seq"], 1)
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})
        self.assertEqual(self.game.ai_delay(data), AI_DELAY)
        self.assertNotEqual(data, before)

    def test_expert_first_line_uses_4x4_bounds(self):
        data = self.solo("expert")
        turn = self.act(data, 4, 3, "h")
        self.assertFalse(turn.finished)
        self.assertEqual(data["h_edges"][4][3], 1)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["size"], 4)
        turn = self.act(data, 3, 4, "v")  # not seat 1's move (solo AI owns it)
        self.assertIn("等我走完", turn.facts)
        self.assertEqual(data["v_edges"][3][4], 0)

    def test_duplicate_edge_rejected_both_directions(self):
        data = self.pvp()
        self.act(data, 0, 0, "h")
        before = copy.deepcopy(data)
        turn = self.game.advance(data, '{"row":0,"col":0,"dir":"h"}', random.Random(1))
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertIn("已经画过", turn.facts)
        self.assertEqual(data, before)
        # Seat 1's turn: duplicate vertical line is rejected too.
        self.act(data, 0, 0, "v")
        before = copy.deepcopy(data)
        turn = self.game.advance(data, {"row": 0, "col": 0, "dir": "v"}, random.Random(1))
        self.assertIn("已经画过", turn.facts)
        self.assertEqual(data, before)

    def test_out_of_bounds_edges_rejected(self):
        invalid = [
            (-1, 0, "h"), (4, 0, "h"), (0, -1, "h"), (0, 3, "h"), (4, 2, "h"),
            (99, 0, "h"), (0, -1, "v"), (0, 4, "v"), (3, 0, "v"), (-1, 0, "v"),
            (2, 4, "v"),
        ]
        for row, col, direction in invalid:
            with self.subTest(row=row, col=col, dir=direction):
                data = self.pvp()
                before = copy.deepcopy(data)
                turn = self.game.advance(data, {"row": row, "col": col, "dir": direction},
                                         random.Random(1))
                self.assertTrue(turn.generated)
                self.assertFalse(turn.finished)
                self.assertIn("超出点阵范围", turn.facts)
                assert_neutral(self, turn.facts)
                self.assertEqual(data, before)
        expert = self.pvp("expert")
        before = copy.deepcopy(expert)
        turn = self.game.advance(expert, {"row": 5, "col": 0, "dir": "h"}, random.Random(1))
        self.assertIn("超出点阵范围", turn.facts)
        self.assertEqual(expert, before)

    def test_invalid_payloads_never_change_state(self):
        invalid = [
            "", "not json", "3", "[]", "null", '{"row": true, "col": 0, "dir": "h"}',
            '{"row": 0, "col": 0, "dir": "x"}', '{"row": 0, "col": 0}',
            '{"action": "line", "row": 0, "col": 0, "dir": "h", "junk": 1}',
            {"edge": [0, 0, "h"]}, {"row": 0, "col": "1", "dir": "h"},
            {"row": 0, "col": 0, "dir": "h", "extra": True},
            {"action": "level", "value": "nightmare"},
        ]
        for phase in ("human", "ai", "solo"):
            with self.subTest(phase=phase):
                if phase == "solo":
                    data = self.solo()
                else:
                    data = self.pvp()
                    if phase == "ai":
                        self.act(data, 0, 0, "h")
                for payload in invalid:
                    before = copy.deepcopy(data)
                    turn = self.game.advance(data, payload, random.Random(1))
                    self.assertTrue(turn.generated)
                    self.assertFalse(turn.finished)
                    self.assertTrue(turn.facts)
                    if phase != "solo":
                        assert_neutral(self, turn.facts)
                    self.assertEqual(data, before)

    def test_solo_wrong_turn_and_unknown_next_do_not_change_state(self):
        data = self.solo()
        self.act(data, 0, 0, "h")
        before = copy.deepcopy(data)
        turn = self.act(data, 0, 1, "h")
        self.assertIn("等我走完", turn.facts)
        self.assertEqual(data, before)
        data["next"] = "seat-0"
        before = copy.deepcopy(data)
        turn = self.act(data, 0, 1, "h")
        self.assertTrue(turn.generated)
        self.assertEqual(data, before)
        self.assertTrue(turn.facts)
        # An unexpected next marker is never treated as a playable side in PvP.
        pvp = self.pvp()
        pvp["next"] = "seat-0"
        before = copy.deepcopy(pvp)
        turn = self.game.advance(pvp, {"row": 0, "col": 0, "dir": "h"}, random.Random(1))
        self.assertEqual(pvp, before)
        self.assertTrue(turn.generated)
        assert_neutral(self, turn.facts)

    async def test_ai_turn_plays_a_legal_non_scoring_line(self):
        data = self.solo()
        self.act(data, 0, 0, "h")
        before = copy.deepcopy(data)
        turn = await self.game.ai_turn(data, random.Random(3), None)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertIn("我在", turn.facts)
        self.assertIn("轮到你了", turn.facts)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["status"], "playing")
        self.assertEqual(len(data["moves"]), 2)
        self.assertEqual(data["moves"][-1]["player"], 2)
        self.assertEqual(data["moves"][-1]["seat"], 1)
        self.assertEqual(len([e for e in all_edges(3)
                              if (data["h_edges"] if e[2] == "h" else data["v_edges"])[e[0]][e[1]]]), 2)
        self.assertIsNone(self.game.ai_delay(data))
        self.assertNotEqual(data, before)
        # The AI never skips a capture: there was none here, so score stayed 0/0.
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})

    def test_single_box_scores_and_keeps_turn(self):
        data = self.solo()
        carve_box(data, 0, 0, missing=(1, 0, "h"))
        data["status"] = "playing"
        before = copy.deepcopy(data)
        turn = self.act(data, 1, 0, "h")
        self.assertFalse(turn.finished)
        self.assertIn("围成 1 个方框", turn.facts)
        self.assertIn("得到 1 分", turn.facts)
        self.assertIn("继续走", turn.facts)
        self.assertEqual(data["owners"][0][0], 1)
        self.assertEqual(data["scores"], {"human": 1, "ai": 0})
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["status"], "playing")
        self.assertIsNone(self.game.ai_delay(data))
        move = data["moves"][-1]
        self.assertEqual(move["boxes"], [[0, 0]])
        self.assertEqual(move["scored"], 1)
        self.assertIs(move["bonus"], True)
        self.assertEqual(data["last_event"]["scored"], 1)
        self.assertEqual(data["last_event"]["outcome"], "")
        self.assertNotEqual(data, before)

    async def test_single_box_ai_scores_and_keeps_turn(self):
        data = self.solo()
        carve_box(data, 0, 0, missing=(1, 0, "h"))
        data["status"] = "playing"
        data["next"] = "ai"
        turn = await self.game.ai_turn(data, random.Random(1), None)
        self.assertFalse(turn.finished)
        self.assertIn("围成 1 个方框", turn.facts)
        self.assertIn("继续走", turn.facts)
        self.assertEqual(data["owners"][0][0], 2)
        self.assertEqual(data["scores"], {"human": 0, "ai": 1})
        self.assertEqual(data["next"], "ai")
        self.assertEqual(self.game.ai_delay(data), AI_DELAY)
        # No further captures exist, so the next AI turn is a quiet line.
        turn = await self.game.ai_turn(data, random.Random(1), None)
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "human")
        self.assertIsNone(self.game.ai_delay(data))
        self.assertEqual(data["scores"], {"human": 0, "ai": 1})

    def test_double_box_horizontal_scores_two_and_keeps_turn(self):
        data = self.solo()
        carve_box(data, 0, 0, missing=(0, 1, "v"))
        carve_box(data, 0, 1, missing=(0, 1, "v"))
        data["status"] = "playing"
        turn = self.act(data, 0, 1, "v")
        self.assertFalse(turn.finished)
        self.assertIn("围成 2 个方框", turn.facts)
        self.assertIn("得到 2 分", turn.facts)
        self.assertEqual(data["owners"][0][0], 1)
        self.assertEqual(data["owners"][0][1], 1)
        self.assertEqual(data["scores"], {"human": 2, "ai": 0})
        self.assertEqual(data["next"], "human")
        move = data["moves"][-1]
        self.assertEqual(sorted(move["boxes"]), [[0, 0], [0, 1]])
        self.assertEqual(move["scored"], 2)
        self.assertEqual(self.game.public(data)["boxes_claimed"], 2)

    def test_double_box_vertical_scores_two_for_seat1(self):
        data = self.pvp()
        carve_box(data, 1, 1, missing=(2, 1, "h"), mark=2)
        carve_box(data, 2, 1, missing=(2, 1, "h"), mark=2)
        data["status"] = "playing"
        data["next"] = "ai"
        turn = self.act(data, 2, 1, "h")
        self.assertFalse(turn.finished)
        self.assertIn("小月", turn.facts)
        self.assertIn("围成 2 个方框", turn.facts)
        self.assertIn("继续走", turn.facts)
        assert_neutral(self, turn.facts)
        self.assertEqual(data["owners"][1][1], 2)
        self.assertEqual(data["owners"][2][1], 2)
        self.assertEqual(data["scores"], {"human": 0, "ai": 2})
        self.assertEqual(data["next"], "ai")
        view = self.game.public(data)
        self.assertEqual(view["seat_scores"], [0, 2])
        self.assertEqual(view["move_count"], 1)

    def test_capture_that_gifts_another_box_keeps_turn(self):
        data = self.solo()
        carve_box(data, 0, 0, missing=(1, 0, "h"))
        # Box (1,0) already has two edges, so h(1,0) also completes... nothing
        # yet, but it turns (1,0) into a three-sided gift for the same mover.
        set_edges(data, [(2, 0, "h"), (1, 0, "v")], 1)
        data["status"] = "playing"
        turn = self.act(data, 1, 0, "h")
        self.assertFalse(turn.finished)
        self.assertIn("围成 1 个方框", turn.facts)
        self.assertEqual(data["next"], "human")
        self.assertEqual(box_count(data, 1, 0), 3)
        self.assertEqual(data["owners"][1][0], 0)
        turn = self.act(data, 1, 1, "v")
        self.assertFalse(turn.finished)
        self.assertIn("围成 1 个方框", turn.facts)
        self.assertEqual(data["owners"][1][0], 1)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["scores"], {"human": 2, "ai": 0})

    def test_mixed_line_marks_still_complete_the_box(self):
        data = self.solo()
        carve_box(data, 0, 0, missing=(1, 0, "h"))
        data["h_edges"][0][0] = 2
        data["v_edges"][0][0] = 1
        data["v_edges"][0][1] = 2
        self.assertEqual(box_count(data, 0, 0), 3)
        data["status"] = "playing"
        turn = self.act(data, 1, 0, "h")
        self.assertFalse(turn.finished)
        self.assertEqual(data["owners"][0][0], 1)
        self.assertEqual(data["scores"], {"human": 1, "ai": 0})

    def test_claiming_does_not_award_more_than_once(self):
        data = self.solo()
        carve_box(data, 0, 0, missing=(1, 0, "h"))
        data["status"] = "playing"
        self.act(data, 1, 0, "h")
        self.assertEqual(data["scores"], {"human": 1, "ai": 0})
        # A later unrelated line changes neither the owner nor the score.
        turn = self.act(data, 0, 2, "h")
        self.assertFalse(turn.finished)
        self.assertEqual(data["owners"][0][0], 1)
        self.assertEqual(data["scores"], {"human": 1, "ai": 0})
        self.assertEqual(data["next"], "ai")

    def test_terminal_advance_is_rejected_without_changes(self):
        claims = self.classic_last_box_claims()
        data = self.endgame("classic", (2, 2), (3, 2, "h"), claims, next_side="human")
        turn = self.act(data, 3, 2, "h")
        self.assertTrue(turn.finished)
        before = copy.deepcopy(data)
        for payload in ({"row": 0, "col": 0, "dir": "h"}, {"row": 1, "col": 0, "dir": "v"},
                        {"action": "level", "value": "expert"}):
            later = self.game.advance(data, payload, random.Random(1))
            self.assertTrue(later.generated)
            self.assertEqual(data, before)
        self.assertIn("已经结束", self.act(data, 0, 0, "h").facts)

    async def test_concede_solo_from_playing_and_ready(self):
        data = self.solo()
        self.act(data, 0, 0, "h")
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["last_event"]["type"], "stopped")
        self.assertEqual(data["event_seq"], 2)
        self.assertEqual(len(data["moves"]), len(before["moves"]))
        self.assertIn("收在这里", turn.facts)
        self.assertIn("1 条线", turn.facts)
        self.assertNotEqual(data, before)
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertIs(view["finished"], True)
        self.assertEqual(view["outcome"], "stopped")
        frozen = copy.deepcopy(data)
        again = self.game.concede(data)
        self.assertTrue(again.finished)
        self.assertEqual(again.outcome, "stopped")
        self.assertEqual(data, frozen)
        # Conceding before the first line is possible too.
        ready = self.solo()
        turn = self.game.concede(ready)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(ready["status"], "stopped")
        self.assertEqual(ready["last_event"]["type"], "stopped")
        self.assertIn("还没画线", turn.facts)
        self.assertEqual(self.game.public(ready)["outcome"], "stopped")

    def test_solo_concede_never_overwrites_a_finished_result(self):
        claims = self.classic_last_box_claims()
        data = self.endgame("classic", (2, 2), (3, 2, "h"), claims, next_side="human")
        self.act(data, 3, 2, "h")
        self.assertEqual(data["status"], "user_won")
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data, before)
        self.assertEqual(self.game.public(data)["outcome"], "user_won")


class DotsBoxesDifficultyTests(DotsBoxesBase):
    def test_switch_level_before_first_line_rebuilds_board(self):
        data = self.solo()
        turn = self.game.advance(data, {"action": "level", "value": "expert"},
                                 random.Random(1))
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertIn("挑战 4×4", turn.facts)
        self.assertIn("40 条边", turn.facts)
        self.assertEqual(data["difficulty"], "expert")
        self.assertEqual(data["size"], 4)
        self.assertEqual(len(data["h_edges"]), 5)
        self.assertTrue(all(len(row) == 4 for row in data["h_edges"]))
        self.assertEqual(len(data["v_edges"]), 4)
        self.assertTrue(all(len(row) == 5 for row in data["v_edges"]))
        self.assertEqual(data["owners"], [[0] * 4 for _ in range(4)])
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["moves"], [])
        self.assertEqual(data["scores"], {"human": 0, "ai": 0})
        self.assertEqual(data["event_seq"], 1)
        self.assertEqual(data["last_event"], {
            "seq": 1, "type": "level", "difficulty": "expert", "size": 4,
        })
        view = self.game.public(data)
        self.assertEqual(view["difficulty"], "expert")
        self.assertEqual(view["size"], 4)
        self.assertEqual(sum(1 for row in view["h"] for v in row if v), 0)
        self.assertEqual(len([e for e in all_edges(4)]), 40)

    def test_switch_level_back_and_forth_advances_event_seq(self):
        data = self.solo()
        self.game.advance(data, {"level": "expert"}, random.Random(1))
        self.game.advance(data, {"difficulty": "classic"}, random.Random(1))
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual(data["size"], 3)
        self.assertEqual(data["event_seq"], 2)
        self.assertEqual(data["last_event"]["seq"], 2)
        self.assertEqual(data["last_event"]["type"], "level")
        self.assertEqual(self.game.public(data)["move_count"], 0)

    def test_switch_level_same_level_is_noop(self):
        data = self.solo()
        before = copy.deepcopy(data)
        turn = self.game.advance(data, {"action": "level", "value": "classic"},
                                 random.Random(1))
        self.assertTrue(turn.generated)
        self.assertIn("已经是", turn.facts)
        self.assertEqual(data, before)
        data = self.solo("expert")
        before = copy.deepcopy(data)
        turn = self.game.advance(data, {"action": "level", "value": "4x4"},
                                 random.Random(1))
        self.assertEqual(data, before)

    def test_switch_level_after_first_line_is_locked(self):
        data = self.solo()
        self.act(data, 0, 0, "h")
        before = copy.deepcopy(data)
        turn = self.game.advance(data, {"action": "level", "value": "expert"},
                                 random.Random(1))
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertIn("锁定", turn.facts)
        self.assertEqual(data, before)
        pvp = self.pvp()
        self.act(pvp, 0, 0, "h")
        before = copy.deepcopy(pvp)
        turn = self.game.advance(pvp, {"level": "expert"}, random.Random(1))
        self.assertIn("锁定", turn.facts)
        assert_neutral(self, turn.facts)
        self.assertEqual(pvp, before)

    def test_switch_level_after_finished_is_locked(self):
        claims = self.classic_last_box_claims()
        data = self.endgame("classic", (2, 2), (3, 2, "h"), claims)
        self.act(data, 3, 2, "h")
        self.assertTrue(self.game.public(data)["finished"])
        before = copy.deepcopy(data)
        turn = self.game.advance(data, {"action": "level", "value": "expert"},
                                 random.Random(1))
        self.assertIn("结束", turn.facts)
        self.assertIn("锁定", turn.facts)
        self.assertEqual(data, before)
        stopped = self.solo()
        self.game.concede(stopped)
        before = copy.deepcopy(stopped)
        turn = self.game.advance(stopped, {"level": "expert"}, random.Random(1))
        self.assertIn("锁定", turn.facts)
        self.assertEqual(stopped, before)

    def test_switch_level_unknown_is_rejected_without_changes(self):
        data = self.solo()
        before = copy.deepcopy(data)
        for payload in ({"action": "level", "value": "nightmare"},
                        {"level": "insane"}):
            turn = self.game.advance(data, payload, random.Random(1))
            self.assertTrue(turn.generated)
            self.assertIn("没有这一档难度", turn.facts)
            self.assertEqual(data, before)
        for payload in ({"action": "level", "value": 4}, {"level": None}):
            turn = self.game.advance(data, payload, random.Random(1))
            self.assertTrue(turn.generated)
            self.assertIn("没看懂", turn.facts)
            self.assertEqual(data, before)

    def test_switch_level_preserves_pvp_flags_and_names(self):
        data = self.pvp()
        turn = self.game.advance(data, {"action": "level", "value": "expert"},
                                 random.Random(1))
        assert_neutral(self, turn.facts)
        self.assert_pvp_flags(data)
        self.assertEqual(data["size"], 4)
        self.assertEqual(data["status"], "ready")
        view = self.game.public(data)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], list(SEATS))
        self.assertEqual(view["seat_scores"], [0, 0])

    def test_switch_level_then_first_line_works_on_new_bounds(self):
        data = self.solo()
        self.game.advance(data, {"action": "level", "value": "expert"}, random.Random(1))
        before = copy.deepcopy(data)
        turn = self.game.advance(data, {"row": 5, "col": 0, "dir": "h"}, random.Random(1))
        self.assertIn("超出点阵范围", turn.facts)
        self.assertEqual(data, before)
        turn = self.act(data, 4, 3, "h")
        self.assertFalse(turn.finished)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["h_edges"][4][3], 1)
        self.assertEqual(self.game.public(data)["difficulty"], "expert")

    def test_restart_keeps_previous_difficulty_and_resets_board(self):
        data = self.solo("expert")
        self.act(data, 4, 3, "h")
        previous = self.game.public(data)
        restarted = self.game.restart({"difficulty": "classic"}, random.Random(2), previous)
        self.assertEqual(restarted["difficulty"], "expert")
        self.assertEqual(restarted["size"], 4)
        self.assertEqual(restarted["status"], "ready")
        self.assertEqual(restarted["next"], "human")
        self.assertEqual(restarted["moves"], [])
        self.assertEqual(restarted["last_move"], None)
        self.assertEqual(sum(v for row in restarted["h_edges"] for v in row), 0)
        self.assertEqual(sum(v for row in restarted["v_edges"] for v in row), 0)
        self.assertEqual(restarted["event_seq"], 0)
        self.assertEqual(restarted["last_event"]["type"], "start")
        classic_prev = self.game.public(self.solo())
        restarted = self.game.restart({"difficulty": "expert"}, random.Random(2), classic_prev)
        self.assertEqual(restarted["difficulty"], "classic")

    def test_restart_ignores_forged_or_invalid_previous_view(self):
        for previous in (None, [], "junk", {"difficulty": "nightmare", "size": 99},
                         {"difficulty": 4}, {"difficulty": ["expert"]}):
            with self.subTest(previous=previous):
                restarted = self.game.restart({}, random.Random(2), previous)
                self.assertEqual(restarted["difficulty"], "classic")
                self.assertEqual(restarted["size"], 3)
                self.assertEqual(restarted["status"], "ready")
        restarted = self.game.restart({"difficulty": "expert"}, random.Random(2), "junk")
        self.assertEqual(restarted["difficulty"], "expert")

    def test_restart_preserves_pvp_identity_from_previous_view(self):
        data = self.pvp("expert")
        self.act(data, 4, 3, "h")
        previous = self.game.public(data)
        rematch = self.game.restart({}, random.Random(5), previous)
        self.assertEqual(rematch["difficulty"], "expert")
        self.assert_pvp_flags(rematch)
        self.assertEqual(rematch["status"], "ready")
        self.assertEqual(rematch["moves"], [])
        self.assertEqual(self.game.public(rematch)["pvp"], True)
        config = {"pvp": True, "seat_names": ["甲", "乙"]}
        started = self.game.restart(config, random.Random(5), None)
        self.assertEqual(started["pvp"], True)
        self.assertEqual(started["seat_names"], ["甲", "乙"])

    def test_restart_after_finished_returns_fresh_ready_state(self):
        data = self.pvp()
        while data["status"] in ("ready", "playing"):
            side = data["next"]
            choice = self.game.choose_move(data, 1 if side == "human" else 2)
            self.act(data, choice["row"], choice["col"], choice["dir"])
        previous = self.game.public(data)
        restarted = self.game.restart({}, random.Random(3), previous)
        self.assertEqual(restarted["status"], "ready")
        self.assertEqual(restarted["next"], "human")
        self.assertEqual(restarted["moves"], [])
        self.assertEqual(restarted["scores"], {"human": 0, "ai": 0})
        self.assertEqual(sum(v for row in restarted["h_edges"] for v in row), 0)
        self.assertEqual(restarted["event_seq"], 0)
        self.assertEqual(restarted["last_event"]["type"], "start")
        self.assert_pvp_flags(restarted)


class DotsBoxesEndgameTests(DotsBoxesBase):
    def test_classic_final_box_seat0_wins_user_won(self):
        claims = self.classic_last_box_claims()
        data = self.endgame("classic", (2, 2), (3, 2, "h"), claims, next_side="human")
        self.assertEqual(self.game.public(data)["scores"], {"human": 4, "ai": 4})
        turn = self.act(data, 3, 2, "h")
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("赢下这局", turn.facts)
        self.assertIn("5 : 4", turn.facts)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["scores"], {"human": 5, "ai": 4})
        self.assertEqual(data["last_event"]["outcome"], "user_won")
        self.assertEqual(data["moves"][-1]["outcome"], "user_won")
        view = self.game.public(data)
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["outcome"], "user_won")
        self.assertIs(view["finished"], True)
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["boxes_claimed"], 9)
        self.assertEqual(view["boxes_left"], 0)
        self.assertIsNone(self.game.ai_delay(data))
        self.assertEqual(view["scores"], {"human": 5, "ai": 4})

    async def test_classic_final_box_seat1_wins_bot_won(self):
        claims = self.classic_last_box_claims()
        data = self.endgame("classic", (2, 2), (3, 2, "h"), claims, next_side="ai")
        turn = await self.game.ai_turn(data, random.Random(1), None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("我以 5 : 4 拿下这局", turn.facts)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["scores"], {"human": 4, "ai": 5})
        self.assertEqual(data["owners"][2][2], 2)
        self.assertIsNone(self.game.ai_delay(data))
        view = self.game.public(data)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["outcome"], "bot_won")
        self.assertTrue(view["finished"])
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["boxes_left"], 0)
        # A finished board refuses further moves.
        before = copy.deepcopy(data)
        later = self.act(data, 0, 0, "h")
        self.assertEqual(data, before)
        self.assertIn("已经结束", later.facts)

    def test_expert_draw_when_seat0_takes_the_last_box(self):
        claims = self.expert_last_box_claims(7)  # human 7, ai 8, last for human
        data = self.endgame("expert", (3, 3), (4, 3, "h"), claims, next_side="human")
        turn = self.act(data, 4, 3, "h")
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertIn("打平", turn.facts)
        self.assertIn("和棋", turn.facts)
        self.assertIn("8 : 8", turn.facts)
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["scores"], {"human": 8, "ai": 8})
        view = self.game.public(data)
        self.assertEqual(view["status"], "draw")
        self.assertEqual(view["outcome"], "draw")
        self.assertTrue(view["finished"])
        self.assertEqual(view["boxes_claimed"], 16)
        self.assertIsNone(self.game.ai_delay(data))

    async def test_expert_draw_when_seat1_takes_the_last_box(self):
        claims = self.expert_last_box_claims(8)  # human 8, ai 7, last for AI
        data = self.endgame("expert", (3, 3), (4, 3, "h"), claims, next_side="ai")
        turn = await self.game.ai_turn(data, random.Random(1), None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertIn("打平", turn.facts)
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["scores"], {"human": 8, "ai": 8})
        self.assertIsNone(self.game.ai_delay(data))

    def test_draw_requires_an_even_box_count(self):
        # 3×3 has nine boxes, so a complete classic round can never be drawn.
        self.assertEqual(DIFFICULTIES["classic"]["boxes"] % 2, 1)
        self.assertEqual(DIFFICULTIES["expert"]["boxes"] % 2, 0)
        data = self.pvp("expert")
        while data["status"] in ("ready", "playing"):
            side = data["next"]
            choice = self.game.choose_move(data, 1 if side == "human" else 2)
            self.act(data, choice["row"], choice["col"], choice["dir"])
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["scores"], {"human": 8, "ai": 8})

    def test_full_ai_vs_ai_classic_game_terminates(self):
        data = self.pvp("classic")
        played = []
        steps = 0
        while data["status"] in ("ready", "playing") and steps < 60:
            side = data["next"]
            choice = self.game.choose_move(data, 1 if side == "human" else 2)
            self.assertIsNotNone(choice)
            move = (choice["row"], choice["col"], choice["dir"])
            self.assertNotIn(move, played)
            self.assertNotIn(move, [e for e in played])
            result = self.act(data, *move)
            self.assertFalse(result.finished and data["status"] not in OUTCOMES)
            played.append(move)
            steps += 1
        self.assertEqual(steps, 24)
        self.assertEqual(len(set(played)), 24)
        self.assertEqual(len(played), 24)
        self.assertIn(data["status"], OUTCOMES)
        self.assertEqual(data["scores"]["human"] + data["scores"]["ai"], 9)
        self.assertEqual(data["owners"][2][2] != 0, True)
        human = data["scores"]["human"]
        ai = data["scores"]["ai"]
        expected = "user_won" if human > ai else "bot_won" if ai > human else "draw"
        self.assertEqual(data["status"], expected)
        view = self.game.public(data)
        self.assertEqual(view["boxes_left"], 0)
        self.assertTrue(view["finished"])
        self.assertIsNotNone(view["last_event"])
        self.assertEqual(view["last_event"]["outcome"], expected)
        self.assertIsNone(self.game.choose_move(data, 1))

    def test_full_ai_vs_ai_expert_game_terminates(self):
        data = self.pvp("expert")
        played = set()
        steps = 0
        started = time.time()
        while data["status"] in ("ready", "playing") and steps < 80:
            side = data["next"]
            choice = self.game.choose_move(data, 1 if side == "human" else 2)
            self.assertIsNotNone(choice)
            move = (choice["row"], choice["col"], choice["dir"])
            self.assertNotIn(move, played)
            self.act(data, *move)
            played.add(move)
            steps += 1
        elapsed = time.time() - started
        self.assertEqual(steps, 40)
        self.assertEqual(len(played), 40)
        self.assertIn(data["status"], OUTCOMES)
        self.assertEqual(data["scores"]["human"] + data["scores"]["ai"], 16)
        self.assertLess(elapsed, 10.0)
        view = self.game.public(data)
        self.assertEqual(view["boxes_left"], 0)
        self.assertEqual(len(view["moves"]), 40)

    async def test_full_solo_game_with_ai_turn(self):
        data = self.solo()
        steps = 0
        saw_ai_turn = False
        while data["status"] in ("ready", "playing") and steps < 60:
            if data["next"] == "human":
                choice = self.game.choose_move(data, 1)
                self.assertIsNotNone(choice)
                self.act(data, choice["row"], choice["col"], choice["dir"])
            else:
                saw_ai_turn = True
                turn = await self.game.ai_turn(data, random.Random(steps), None)
                self.assertTrue(turn.generated)
            steps += 1
            if data["status"] in ("ready", "playing"):
                delay = self.game.ai_delay(data)
                if data["next"] == "ai":
                    self.assertEqual(delay, AI_DELAY)
                    self.assertEqual(data["status"], "playing")
                else:
                    self.assertIsNone(delay)
        self.assertTrue(saw_ai_turn)
        self.assertIn(data["status"], OUTCOMES)
        self.assertLessEqual(steps, 30)
        self.assertEqual(data["scores"]["human"] + data["scores"]["ai"], 9)
        self.assertEqual(self.game.public(data)["boxes_left"], 0)
        self.assertIsNone(self.game.ai_delay(data))
        # Every AI move is recorded as seat 1 / player 2.
        ai_moves = [m for m in data["moves"] if m["player"] == 2]
        self.assertTrue(ai_moves)
        self.assertTrue(all(m["seat"] == 1 for m in ai_moves))
        self.assertEqual(len(data["moves"]), steps)


class DotsBoxesAITests(DotsBoxesBase):
    def test_choose_move_is_legal_on_empty_boards(self):
        for difficulty in ("classic", "expert"):
            for player in (1, 2):
                with self.subTest(difficulty=difficulty, player=player):
                    data = self.pvp(difficulty)
                    choice = self.game.choose_move(data, player)
                    self.assertIsNotNone(choice)
                    self.assertEqual(set(choice), {"row", "col", "dir", "gain", "nodes", "mode"})
                    r, c, direction = choice["row"], choice["col"], choice["dir"]
                    self.assertIn((r, c, direction), list(all_edges(data["size"])))
                    self.assertEqual(choice["mode"], "safe")
                    self.assertEqual(choice["gain"], 0)
                    self.assertEqual(choice["nodes"], 0)

    def test_choose_move_accepts_public_view_and_defaults_to_next_side(self):
        data = self.pvp()
        view = self.game.public(data)
        choice = self.game.choose_move(view, 1)
        self.assertIsNotNone(choice)
        self.assertEqual(choice["mode"], "safe")
        data["next"] = "ai"
        self.assertIsNotNone(self.game.choose_move(data))

    def test_ai_captures_available_box(self):
        data = self.solo()
        carve_box(data, 0, 0, missing=(1, 0, "h"))
        data["status"] = "playing"
        for player in (1, 2):
            with self.subTest(player=player):
                choice = self.game.choose_move(data, player)
                self.assertEqual(choice["mode"], "capture")
                self.assertEqual(choice["gain"], 1)
                self.assertEqual((choice["row"], choice["col"], choice["dir"]), (1, 0, "h"))

    def test_ai_prefers_double_capture(self):
        data = self.solo()
        carve_box(data, 1, 1, missing=(1, 2, "v"))
        carve_box(data, 1, 2, missing=(1, 2, "v"))
        data["status"] = "playing"
        choice = self.game.choose_move(data, 2)
        self.assertEqual(choice["mode"], "capture")
        self.assertEqual(choice["gain"], 2)
        self.assertEqual((choice["row"], choice["col"], choice["dir"]), (1, 2, "v"))

    def test_ai_takes_capture_instead_of_safe_edge(self):
        data = self.solo()
        carve_box(data, 0, 0, missing=(1, 0, "h"))
        data["status"] = "playing"
        # Plenty of safe edges remain, but the capture is compulsory.
        choice = self.game.choose_move(data, 1)
        self.assertEqual(choice["mode"], "capture")
        self.assertGreaterEqual(choice["gain"], 1)
        self.assertEqual((choice["row"], choice["col"], choice["dir"]), (1, 0, "h"))

    def test_ai_avoids_gift_when_safe_edge_exists(self):
        data = self.solo()
        set_edges(data, [(0, 0, "h"), (0, 0, "v")], 1)  # box (0,0) has two edges
        data["status"] = "playing"
        choice = self.game.choose_move(data, 1)
        self.assertEqual(choice["mode"], "safe")
        self.assertEqual(choice["gain"], 0)
        move = (choice["row"], choice["col"], choice["dir"])
        self.assertNotIn(move, [(1, 0, "h"), (0, 1, "v")])
        self.act(data, *move)
        # Nobody is handed a three-sided box by the AI's quiet move.
        for r in range(3):
            for c in range(3):
                self.assertNotEqual(box_count(data, r, c), 3)

    def test_ai_forced_sacrifice_uses_bounded_search(self):
        data = self.solo()
        set_edges(data, [(r, c, "h") for r, c in SACRIFICE_H], 1)
        set_edges(data, [(r, c, "v") for r, c in SACRIFICE_V], 1)
        data["status"] = "playing"
        before = copy.deepcopy(data)
        choice = self.game.choose_move(data, 1)
        self.assertEqual(choice["mode"], "sacrifice")
        self.assertEqual(choice["gain"], 0)
        self.assertGreater(choice["nodes"], 0)
        self.assertLessEqual(choice["nodes"], NODE_LIMIT)
        self.assertEqual(data, before)
        # No capture and no safe edge exist: every remaining line is a gift.
        legal = [e for e in all_edges(3)
                 if not (data["h_edges"] if e[2] == "h" else data["v_edges"])[e[0]][e[1]]]
        self.assertEqual(len(legal), 11)
        for move in legal:
            gain = greedy_gain_after(data, move)
            self.assertGreater(gain, 0)

    def test_ai_forced_sacrifice_picks_the_least_damaging_line(self):
        data = self.solo()
        set_edges(data, [(r, c, "h") for r, c in SACRIFICE_H], 1)
        set_edges(data, [(r, c, "v") for r, c in SACRIFICE_V], 1)
        data["status"] = "playing"
        choice = self.game.choose_move(data, 1)
        chosen = (choice["row"], choice["col"], choice["dir"])
        legal = [e for e in all_edges(3)
                 if not (data["h_edges"] if e[2] == "h" else data["v_edges"])[e[0]][e[1]]]
        gains = {move: greedy_gain_after(data, move) for move in legal}
        self.assertEqual(len(set(gains.values())), 3)  # 2, 3 and 6 boxes
        self.assertEqual(gains[chosen], min(gains.values()))
        self.assertEqual(gains[chosen], 2)
        self.assertLess(gains[chosen], max(gains.values()))
        self.assertEqual(self.game.choose_move(data, 2)["mode"], "sacrifice")

    def test_ai_choice_is_deterministic_and_pure(self):
        data = self.solo()
        set_edges(data, [(r, c, "h") for r, c in SACRIFICE_H], 1)
        set_edges(data, [(r, c, "v") for r, c in SACRIFICE_V], 1)
        data["status"] = "playing"
        before = copy.deepcopy(data)
        first = self.game.choose_move(data, 1)
        second = self.game.choose_move(copy.deepcopy(data), 1)
        third = self.game.choose_move(data, 1)
        self.assertEqual(first, second)
        self.assertEqual(first, third)
        self.assertEqual(data, before)
        self.assertEqual(json.loads(json.dumps(first)), first)

    def test_ai_node_budget_and_depth_are_respected(self):
        data = self.solo()
        set_edges(data, [(r, c, "h") for r, c in SACRIFICE_H], 1)
        set_edges(data, [(r, c, "v") for r, c in SACRIFICE_V], 1)
        data["status"] = "playing"
        legal = [e for e in all_edges(3)
                 if not (data["h_edges"] if e[2] == "h" else data["v_edges"])[e[0]][e[1]]]
        for limit in (1, 5, 20, 100, 500):
            with self.subTest(limit=limit):
                choice = self.game.choose_move(data, 1, node_limit=limit)
                self.assertIsNotNone(choice)
                self.assertLessEqual(choice["nodes"], limit)
                self.assertEqual(choice["mode"], "sacrifice")
                self.assertIn((choice["row"], choice["col"], choice["dir"]), legal)
        shallow = self.game.choose_move(data, 1, max_depth=1)
        self.assertIn((shallow["row"], shallow["col"], shallow["dir"]), legal)
        self.assertEqual(shallow["mode"], "sacrifice")

    def test_ai_search_is_fast_on_large_forced_positions(self):
        data = self.pvp("expert")
        # Every horizontal edge drawn: all 16 boxes have two edges; every
        # remaining vertical edge hands over a chain, so the search runs.
        for r in range(5):
            for c in range(4):
                data["h_edges"][r][c] = 1
        data["status"] = "playing"
        started = time.time()
        choice = self.game.choose_move(data, 1)
        elapsed = time.time() - started
        self.assertEqual(choice["mode"], "sacrifice")
        self.assertLessEqual(choice["nodes"], NODE_LIMIT)
        self.assertGreater(choice["nodes"], 0)
        self.assertLess(elapsed, 2.0)

    def test_ai_never_skips_a_capture_in_a_complete_game(self):
        data = self.pvp("expert")
        checked_captures = 0
        while data["status"] in ("ready", "playing"):
            side = data["next"]
            player = 1 if side == "human" else 2
            captures = []
            for r, c, direction in all_edges(4):
                if (data["h_edges"] if direction == "h" else data["v_edges"])[r][c]:
                    continue
                gains = 0
                for br, bc in adjacent_boxes(4, r, c, direction):
                    if box_count(data, br, bc) == 3:
                        gains += 1
                if gains:
                    captures.append((r, c, direction))
            choice = self.game.choose_move(data, player)
            move = (choice["row"], choice["col"], choice["dir"])
            if captures:
                checked_captures += 1
                self.assertEqual(choice["mode"], "capture")
                self.assertGreaterEqual(choice["gain"], 1)
                self.assertIn(move, captures)
                self.act(data, *move)
            else:
                self.assertNotEqual(choice["mode"], "capture")
                if choice["mode"] == "safe":
                    self.act(data, *move)
                    for r in range(4):
                        for c in range(4):
                            self.assertNotEqual(box_count(data, r, c), 3)
                else:
                    self.act(data, *move)
        self.assertGreater(checked_captures, 0)
        self.assertIn(data["status"], OUTCOMES)

    async def test_ai_chain_turns_are_scheduled_until_quiet(self):
        data = self.solo()
        carve_box(data, 0, 0, missing=(1, 0, "h"))
        set_edges(data, [(2, 0, "h"), (1, 0, "v")], 1)
        data["status"] = "playing"
        data["next"] = "ai"
        self.assertEqual(self.game.ai_delay(data), AI_DELAY)
        first = await self.game.ai_turn(data, random.Random(1), None)
        self.assertFalse(first.finished)
        self.assertIn("围成 1 个方框", first.facts)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(self.game.ai_delay(data), AI_DELAY)
        self.assertEqual(data["scores"]["ai"], 1)
        second = await self.game.ai_turn(data, random.Random(1), None)
        self.assertFalse(second.finished)
        self.assertIn("围成 1 个方框", second.facts)
        self.assertEqual(data["scores"]["ai"], 2)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(self.game.ai_delay(data), AI_DELAY)
        third = await self.game.ai_turn(data, random.Random(1), None)
        self.assertFalse(third.finished)
        self.assertEqual(data["next"], "human")
        self.assertIsNone(self.game.ai_delay(data))
        self.assertEqual(data["scores"]["ai"], 2)

    def test_choose_move_returns_none_for_full_or_invalid_boards(self):
        self.assertIsNone(self.game.choose_move(None))
        self.assertIsNone(self.game.choose_move({}))
        self.assertIsNone(self.game.choose_move({"difficulty": "classic"}))
        self.assertIsNone(self.game.choose_move({"difficulty": "bogus"}))
        self.assertIsNone(self.game.choose_move({"difficulty": "classic",
                                                "h_edges": [[1]], "v_edges": []}))
        full = self.solo()
        for r in range(4):
            for c in range(3):
                full["h_edges"][r][c] = 1
        for r in range(3):
            for c in range(4):
                full["v_edges"][r][c] = 1
        full["status"] = "playing"
        self.assertIsNone(self.game.choose_move(full, 1))
        self.assertIsNone(self.game.choose_move(self.game.public(full), 1))

    def test_choose_move_does_not_depend_on_rng(self):
        data = self.solo("expert")
        first = self.game.choose_move(data, 1)
        second = self.game.choose_move(data, 2)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        # Both players see the same empty board, so both pick a safe line.
        self.assertEqual(first["mode"], "safe")
        self.assertEqual(second["mode"], "safe")


class DotsBoxesPvpTests(DotsBoxesBase):
    def test_pvp_opening_and_instructions_are_neutral(self):
        game, data = self.game, self.pvp()
        opening = game.opening(data)
        self.assertFalse(opening.finished)
        self.assertTrue(opening.generated)
        for phrase in ("双人点格棋", "阿明", "小月", "金线", "先手", "墨绿线",
                       "后手", "3×3", "4×4 个点", "24 条边", "和棋", "难度"):
            self.assertIn(phrase, opening.facts)
        assert_neutral(self, opening.facts)
        instructions = game.instructions(data)
        for phrase in ("阿明", "小月", "轮流", "方框", "继续走", "和棋",
                       "首条线落下后难度锁定", '"dir":"h|v"', "{\"action\":\"level\""):
            self.assertIn(phrase, instructions)
        assert_neutral(self, instructions)
        # Missing or blank names fall back to neutral seat labels.
        nameless = self.pvp()
        nameless.pop("seat_names")
        self.assertIn("玩家 1", game.opening(nameless).facts)
        self.assertIn("玩家 2", game.opening(nameless).facts)
        self.assertEqual(game.public(nameless)["seat_names"], ["玩家 1", "玩家 2"])
        # Solo wording is untouched.
        solo = self.solo()
        solo_opening = game.opening(solo)
        self.assertFalse(solo_opening.generated)
        self.assertIn("你执金线先手", solo_opening.facts)
        self.assertIn("我执墨绿线后手", solo_opening.facts)
        self.assertIn("伙伴", game.instructions(solo))
        self.assertNotIn("玩家 1", solo_opening.facts)
        self.assertIn("点任意一条边", solo_opening.facts)

    def test_pvp_both_seats_move_according_to_next(self):
        game, data = self.game, self.pvp()
        first = game.advance(data, {"row": 0, "col": 0, "dir": "h"}, random.Random(1))
        self.assertFalse(first.finished)
        self.assertTrue(first.generated)
        self.assertIn("阿明", first.facts)
        self.assertIn("轮到小月", first.facts)
        assert_neutral(self, first.facts)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["h_edges"][0][0], 1)
        self.assertEqual(data["moves"][0]["seat"], 0)
        view = game.public(data)
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["turn"], "ai")
        self.assertEqual(view["last_move"]["seat"], 0)
        self.assertEqual(view["seat_scores"], [0, 0])
        second = game.advance(data, {"row": 0, "col": 1, "dir": "h"}, random.Random(1))
        self.assertFalse(second.finished)
        self.assertIn("小月", second.facts)
        self.assertIn("轮到阿明", second.facts)
        assert_neutral(self, second.facts)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["h_edges"][0][1], 2)
        self.assertEqual([m["player"] for m in data["moves"]], [1, 2])
        self.assertEqual([m["seat"] for m in data["moves"]], [0, 1])
        self.assertEqual(game.public(data)["last_move"]["seat"], 1)
        self.assert_pvp_flags(data)

    def test_pvp_capture_keeps_the_same_seat_turn(self):
        game, data = self.game, self.pvp()
        carve_box(data, 0, 0, missing=(1, 0, "h"))
        data["status"] = "playing"
        data["next"] = "ai"
        turn = self.act(data, 1, 0, "h")
        self.assertFalse(turn.finished)
        self.assertIn("小月", turn.facts)
        self.assertIn("围成 1 个方框", turn.facts)
        self.assertIn("继续走", turn.facts)
        assert_neutral(self, turn.facts)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["scores"], {"human": 0, "ai": 1})
        self.assertEqual(game.public(data)["seat_scores"], [0, 1])
        # Seat 1 still owns the turn and may draw a quiet line next.
        turn = self.act(data, 2, 2, "h")
        self.assertFalse(turn.finished)
        self.assertIn("轮到阿明", turn.facts)
        self.assertEqual(data["next"], "human")
        self.assertEqual([m["seat"] for m in data["moves"]], [1, 1])

    def test_pvp_seat0_win_is_user_won(self):
        claims = self.classic_last_box_claims()
        data = self.endgame("classic", (2, 2), (3, 2, "h"), claims,
                            next_side="human", pvp=True)
        turn = self.act(data, 3, 2, "h")
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("阿明", turn.facts)
        self.assertIn("5 : 4", turn.facts)
        self.assertIn("拿下这局", turn.facts)
        assert_neutral(self, turn.facts)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], "ai")
        self.assertIsNone(self.game.ai_delay(data))
        view = self.game.public(data)
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["outcome"], "user_won")
        self.assertEqual(view["seat_scores"], [5, 4])
        self.assertEqual(view["next"], "ai")
        self.assert_pvp_flags(data)

    def test_pvp_seat1_win_is_bot_won(self):
        claims = self.classic_last_box_claims()
        data = self.endgame("classic", (2, 2), (3, 2, "h"), claims,
                            next_side="ai", pvp=True)
        turn = self.act(data, 3, 2, "h")
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("小月", turn.facts)
        self.assertIn("4 : 5", turn.facts)
        self.assertIn("拿下这局", turn.facts)
        assert_neutral(self, turn.facts)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "human")
        self.assertIsNone(self.game.ai_delay(data))
        view = self.game.public(data)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["outcome"], "bot_won")
        self.assertEqual(view["seat_scores"], [4, 5])
        self.assertEqual(view["next"], "human")

    def test_pvp_draw_is_neutral(self):
        claims = self.expert_last_box_claims(7)
        data = self.endgame("expert", (3, 3), (4, 3, "h"), claims,
                            next_side="human", pvp=True)
        turn = self.act(data, 4, 3, "h")
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertIn("和棋", turn.facts)
        self.assertIn("打平", turn.facts)
        self.assertIn("8 : 8", turn.facts)
        assert_neutral(self, turn.facts)
        self.assertEqual(data["status"], "draw")
        self.assertEqual(data["next"], "human")
        view = self.game.public(data)
        self.assertEqual(view["status"], "draw")
        self.assertEqual(view["seat_scores"], [8, 8])
        self.assertTrue(view["finished"])

    def test_pvp_concede_seat0_forfeits_to_seat1(self):
        game, data = self.game, self.pvp()
        self.act(data, 0, 0, "h")       # seat 0
        self.act(data, 0, 1, "h")       # seat 1 -> seat 0 to move
        self.assertEqual(data["next"], "human")
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("阿明认输了", turn.facts)
        self.assertIn("小月拿下", turn.facts)
        assert_neutral(self, turn.facts)
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["last_event"]["type"], "concede")
        self.assertEqual(data["last_event"]["seat"], 0)
        self.assertEqual(data["last_event"]["outcome"], "bot_won")
        self.assertEqual(len(data["moves"]), 2)
        view = game.public(data)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["outcome"], "bot_won")
        self.assertTrue(view["finished"])
        self.assertEqual(view["boxes_claimed"], 0)
        self.assert_pvp_flags(data)

    def test_pvp_concede_seat1_forfeits_to_seat0(self):
        game, data = self.game, self.pvp()
        self.act(data, 0, 0, "h")       # seat 0 -> seat 1 to move
        self.assertEqual(data["next"], "ai")
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertIn("小月认输了", turn.facts)
        self.assertIn("阿明拿下", turn.facts)
        assert_neutral(self, turn.facts)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["last_event"]["seat"], 1)
        self.assertEqual(data["last_event"]["outcome"], "user_won")
        view = game.public(data)
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["seat_scores"], [0, 0])
        self.assertIsNone(game.ai_delay(data))

    def test_pvp_concede_never_overwrites_a_finished_result(self):
        game = self.game
        claims = self.classic_last_box_claims()
        for next_side, outcome in (("human", "user_won"), ("ai", "bot_won")):
            with self.subTest(outcome=outcome):
                data = self.endgame("classic", (2, 2), (3, 2, "h"), claims,
                                    next_side=next_side, pvp=True)
                self.act(data, 3, 2, "h")
                self.assertEqual(data["status"], outcome)
                before = copy.deepcopy(data)
                again = game.concede(data)
                self.assertTrue(again.finished)
                self.assertEqual(again.outcome, outcome)
                assert_neutral(self, again.facts)
                self.assertEqual(data, before)
                self.assertEqual(game.public(data)["outcome"], outcome)
                later = self.act(data, 0, 0, "h")
                self.assertEqual(data, before)
                self.assertTrue(later.generated)
        draw = self.endgame("expert", (3, 3), (4, 3, "h"),
                            self.expert_last_box_claims(7), next_side="human", pvp=True)
        self.act(draw, 4, 3, "h")
        self.assertEqual(draw["status"], "draw")
        before = copy.deepcopy(draw)
        again = game.concede(draw)
        self.assertEqual(again.outcome, "draw")
        self.assertEqual(draw, before)

    async def test_pvp_ai_delay_is_none_and_ai_turn_is_harmless(self):
        game, data = self.game, self.pvp()
        self.assertIsNone(game.ai_delay(data))
        self.act(data, 0, 0, "h")
        self.assertEqual(data["next"], "ai")
        self.assertIsNone(game.ai_delay(data))
        before = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), None)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.facts)
        assert_neutral(self, turn.facts)
        self.assertEqual(data, before)
        self.assertIsNone(game.ai_delay(data))
        # Calling ai_turn while it is seat 0's move is harmless too.
        data2 = self.pvp()
        before = copy.deepcopy(data2)
        turn = await game.ai_turn(data2, random.Random(1), None)
        self.assertEqual(data2, before)
        self.assertTrue(turn.generated)
        assert_neutral(self, turn.facts)

    def test_pvp_hint_for_either_side_never_mutates(self):
        game, data = self.game, self.pvp()
        for stage in ("human", "ai"):
            with self.subTest(stage=stage):
                if stage == "ai":
                    self.act(data, 0, 0, "h")
                    self.assertEqual(data["next"], "ai")
                before = copy.deepcopy(data)
                turn = game.hint(data)
                self.assertTrue(turn.generated)
                self.assertFalse(turn.finished)
                self.assertIn("提示", turn.facts)
                self.assertNotIn("nodes", turn.facts)
                assert_neutral(self, turn.facts)
                self.assertEqual(data, before)
                edge = hint_edge(turn.facts)
                self.assertIsNotNone(edge)
                r, c, direction = edge
                self.assertTrue(0 <= r <= data["size"] and 0 <= c <= data["size"])
                self.assertEqual((data["h_edges"] if direction == "h"
                                  else data["v_edges"])[r][c], 0)
        # A capture hint mentions the box instead of mutating the board.
        capture = self.pvp()
        carve_box(capture, 0, 0, missing=(1, 0, "h"))
        capture["status"] = "playing"
        capture["next"] = "human"
        before = copy.deepcopy(capture)
        turn = game.hint(capture)
        self.assertIn("可以立刻围成 1 个方框", turn.facts)
        self.assertEqual(hint_edge(turn.facts), (1, 0, "h"))
        assert_neutral(self, turn.facts)
        self.assertEqual(capture, before)

    def test_pvp_invalid_payloads_and_unknown_next_do_not_change_state(self):
        invalid = [
            "", "bad", "{}", '{"row": 0, "col": 0}',
            '{"row": 0, "col": 0, "dir": "x"}', '{"row": 0, "col": 0, "dir": "h", "x": 1}',
            '{"row": -1, "col": 0, "dir": "h"}', '{"row": 0, "col": 9, "dir": "h"}',
            {"row": True, "col": 0, "dir": "h"}, {"row": 0.0, "col": 0, "dir": "h"},
            {"action": "level", "value": "nope"},
            {"action": "line", "row": 0, "col": 0, "dir": "h", "x": 1},
        ]
        data = self.pvp()
        for stage in ("human", "ai"):
            with self.subTest(stage=stage):
                if stage == "ai":
                    self.act(data, 0, 0, "h")
                for payload in invalid:
                    before = copy.deepcopy(data)
                    turn = self.game.advance(data, payload, random.Random(1))
                    self.assertTrue(turn.generated)
                    self.assertFalse(turn.finished)
                    self.assertTrue(turn.facts)
                    assert_neutral(self, turn.facts)
                    self.assertEqual(data, before)
        data["next"] = "nobody"
        before = copy.deepcopy(data)
        turn = self.game.advance(data, {"row": 0, "col": 1, "dir": "h"}, random.Random(1))
        self.assertEqual(data, before)
        self.assertTrue(turn.generated)
        assert_neutral(self, turn.facts)

    async def test_pvp_level_switch_before_start_is_neutral(self):
        game, data = self.game, self.pvp()
        turn = game.advance(data, {"action": "level", "value": "expert"},
                            random.Random(1))
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        assert_neutral(self, turn.facts)
        self.assert_pvp_flags(data)
        self.assertEqual(data["size"], 4)
        self.assertEqual(data["status"], "ready")
        view = game.public(data)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], list(SEATS))
        self.assertEqual(view["difficulty"], "expert")
        self.assertEqual(view["seat_scores"], [0, 0])
        # PvP still has no local AI after a switch.
        self.assertIsNone(game.ai_delay(data))
        before = copy.deepcopy(data)
        turn = await game.ai_turn(data, random.Random(1), None)
        self.assertEqual(data, before)
        self.assertTrue(turn.generated)
        assert_neutral(self, turn.facts)

    def test_pvp_flags_survive_start_restart_play_hint_concede(self):
        game = self.game
        config = {"pvp": True, "seat_names": list(SEATS)}
        data = game.start(config, random.Random(2))
        self.assert_pvp_flags(data)
        restarted = game.restart(config, random.Random(3), None)
        self.assert_pvp_flags(restarted)
        previous_view = game.public(data)
        rematch = game.restart({}, random.Random(4), previous_view)
        self.assert_pvp_flags(rematch)
        self.assertEqual(rematch["status"], "ready")
        self.assertEqual(rematch["moves"], [])

        game.hint(data)
        self.assert_pvp_flags(data)
        game.advance(data, {"action": "level", "value": "expert"}, random.Random(1))
        self.assert_pvp_flags(data)
        game.advance(data, {"row": 4, "col": 3, "dir": "h"}, random.Random(1))
        self.assert_pvp_flags(data)
        game.hint(data)
        self.assert_pvp_flags(data)
        game.advance(data, {"row": 0, "col": 0, "dir": "h"}, random.Random(1))
        self.assert_pvp_flags(data)
        game.concede(data)
        self.assert_pvp_flags(data)
        view = game.public(data)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], list(SEATS))
        self.assertTrue(view["finished"])
        # Public view of the rematch is also marked PvP.
        self.assertEqual(game.public(rematch)["pvp"], True)

    def test_pvp_describe_action_names_the_moving_seat(self):
        game, data = self.game, self.pvp()
        self.assertEqual(game.describe_action(data, {"row": 0, "col": 0, "dir": "h"}),
                         "阿明（金线）在第 1 行第 1 列的点向右画线")
        self.act(data, 0, 0, "h")
        before = copy.deepcopy(data)
        self.assertEqual(game.describe_action(data, {"row": 0, "col": 1, "dir": "h"}),
                         "小月（墨绿线）在第 1 行第 2 列的点向右画线")
        self.assertEqual(data, before)
        self.assertIn("无法识别", game.describe_action(data, "not json"))
        self.assertIn("范围外", game.describe_action(data, {"row": 9, "col": 0, "dir": "h"}))
        self.assertEqual(game.describe_action(data, {"action": "level", "value": "expert"}),
                         "把难度切换到「挑战 4×4」")
        self.assertIn("无效", game.describe_action(data, {"action": "level", "value": "x"}))
        solo = self.solo()
        self.assertEqual(game.describe_action(solo, {"row": 0, "col": 0, "dir": "h"}),
                         "你想在第 1 行第 1 列的点向右画线")

    def test_pvp_scene_details_use_seat_names_and_scores(self):
        game, data = self.game, self.pvp()
        self.act(data, 0, 0, "h")
        self.act(data, 0, 1, "h")
        view = game.public(data)
        details = game.scene_details(view)
        self.assertIs(details["pvp"], True)
        self.assertEqual(details["seat_names"], list(SEATS))
        self.assertEqual(details["seat_scores"], [0, 0])
        self.assertEqual(details["status"], "playing")
        self.assertEqual(details["next"], "human")
        self.assertIn("阿明", details["summary"])
        self.assertIn("小月", details["summary"])
        self.assertIn("轮到阿明", details["summary"])
        self.assertIn("点格棋", details["summary"])
        for phrase in ("用户", "伙伴", "AI"):
            self.assertNotIn(phrase, details["summary"])
        self.assertEqual(details["move_count"], 2)
        self.assertEqual([item["actor"] for item in details["recent_moves"]],
                         ["human", "ai"])
        self.assertEqual(details["last_move"]["label"], "第 1 行第 2 列的点向右")
        self.assertEqual(details["last_move"]["actor"], "ai")

        claims = self.classic_last_box_claims()
        won = self.endgame("classic", (2, 2), (3, 2, "h"), claims,
                           next_side="human", pvp=True)
        self.act(won, 3, 2, "h")
        details = game.scene_details(game.public(won))
        self.assertEqual(details["status"], "user_won")
        self.assertIn("阿明（金线）以 5 : 4 赢下这局", details["summary"])
        for phrase in ("用户", "伙伴", "AI"):
            self.assertNotIn(phrase, details["summary"])
        self.assertEqual(details["seat_scores"], [5, 4])
        self.assertEqual(details["boxes_claimed"], 9)

        lost = self.endgame("classic", (2, 2), (3, 2, "h"), claims,
                            next_side="ai", pvp=True)
        self.act(lost, 3, 2, "h")
        details = game.scene_details(game.public(lost))
        self.assertIn("小月（墨绿线）以 5 : 4 赢下这局", details["summary"])
        draw = self.endgame("expert", (3, 3), (4, 3, "h"),
                            self.expert_last_box_claims(7), next_side="human", pvp=True)
        self.act(draw, 4, 3, "h")
        details = game.scene_details(game.public(draw))
        self.assertEqual(details["status"], "draw")
        self.assertIn("和棋", details["summary"])

    def test_pvp_json_roundtrip_and_dict_payloads(self):
        game, data = self.game, self.pvp()
        turn = game.advance(data, '{"row": 0, "col": 0, "dir": "h"}', random.Random(1))
        self.assertFalse(turn.finished)
        encoded = json.dumps(data, ensure_ascii=False)
        restored = json.loads(encoded)
        self.assertEqual(restored, data)
        turn = game.advance(restored, {"row": 0, "col": 1, "dir": "h"}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(restored["next"], "human")
        self.assert_pvp_flags(restored)
        self.assertEqual(restored["moves"][-1]["seat"], 1)
        view = game.public(restored)
        self.assertEqual(set(view), set(PVP_PUBLIC_KEYS))

    def test_pvp_restart_keeps_seats_from_previous_view_even_after_expert(self):
        data = self.pvp("expert")
        self.act(data, 4, 3, "h")
        previous = self.game.public(data)
        rematch = self.game.restart({}, random.Random(6), previous)
        self.assert_pvp_flags(rematch)
        self.assertEqual(rematch["difficulty"], "expert")
        self.assertEqual(rematch["status"], "ready")
        self.assertEqual(rematch["next"], "human")
        self.assertEqual(rematch["moves"], [])
        self.assertEqual(self.game.public(rematch)["seat_scores"], [0, 0])


class DotsBoxesHintSceneMiscTests(DotsBoxesBase):
    def test_hint_suggests_a_legal_safe_line_without_mutating(self):
        game, data = self.game, self.solo()
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertIn("提示", turn.facts)
        self.assertIn("首条线落下后难度锁定", turn.facts)
        self.assertEqual(data, before)
        edge = hint_edge(turn.facts)
        self.assertIsNotNone(edge)
        r, c, direction = edge
        self.assertEqual((data["h_edges"] if direction == "h"
                          else data["v_edges"])[r][c], 0)
        self.assertIn((r, c, direction), list(all_edges(3)))
        # Hinting again is deterministic and still does not touch the board.
        self.assertEqual(game.hint(data).facts, turn.facts)
        self.assertEqual(data, before)

    def test_hint_prefers_an_available_capture(self):
        game, data = self.game, self.solo()
        carve_box(data, 0, 0, missing=(1, 0, "h"))
        data["status"] = "playing"
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertTrue(turn.generated)
        self.assertIn("可以立刻围成 1 个方框", turn.facts)
        self.assertEqual(hint_edge(turn.facts), (1, 0, "h"))
        self.assertEqual(data, before)

    def test_hint_waits_for_the_solo_ai(self):
        game, data = self.game, self.solo()
        self.act(data, 0, 0, "h")
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertTrue(turn.generated)
        self.assertIn("等我走完", turn.facts)
        self.assertEqual(data, before)

    def test_hint_on_terminal_and_damaged_states(self):
        game = self.game
        data = self.solo()
        self.act(data, 0, 0, "h")
        game.concede(data)
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertTrue(turn.generated)
        self.assertIn("已经结束", turn.facts)
        self.assertEqual(data, before)
        for raw in (None, [], "x", {}, {"difficulty": "classic"}):
            with self.subTest(raw=raw):
                turn = game.hint(raw)
                self.assertTrue(turn.generated)
                self.assertTrue(turn.facts)
        broken = self.solo()
        broken["h_edges"] = "broken"
        before = copy.deepcopy(broken)
        turn = game.hint(broken)
        self.assertTrue(turn.generated)
        self.assertTrue(turn.facts)
        self.assertEqual(broken, before)

    def test_describe_action_line_level_and_bad_input(self):
        game = self.game
        solo = self.solo()
        self.assertEqual(game.describe_action(solo, {"row": 0, "col": 0, "dir": "h"}),
                         "你想在第 1 行第 1 列的点向右画线")
        self.assertEqual(game.describe_action(solo, '{"row": 2, "col": 1, "dir": "v"}'),
                         "你想在第 3 行第 2 列的点向下画线")
        self.assertIn("无法识别", game.describe_action(solo, "nope"))
        self.assertIn("无法识别", game.describe_action(solo, {"row": 0, "col": 0}))
        self.assertIn("范围外", game.describe_action(solo, {"row": 4, "col": 0, "dir": "h"}))
        self.assertEqual(game.describe_action(solo, {"action": "level", "value": "expert"}),
                         "把难度切换到「挑战 4×4」")
        self.assertIn("无效", game.describe_action(solo, {"action": "level", "value": "x"}))
        self.assertEqual(game.describe_action(None, {"row": 0, "col": 0, "dir": "h"}),
                         "你想在第 1 行第 1 列的点向右画线")

    def test_scene_details_ready_and_playing_solo(self):
        game, data = self.game, self.solo()
        details = game.scene_details(game.public(data))
        self.assertEqual(details["status"], "ready")
        self.assertEqual(details["next"], "human")
        self.assertEqual(details["move_count"], 0)
        self.assertEqual(details["scores"], {"human": 0, "ai": 0})
        self.assertEqual(details["box_total"], 9)
        self.assertEqual(details["boxes_claimed"], 0)
        self.assertIn("还没画线", details["summary"])
        self.assertIn("等待用户", details["summary"])
        self.assertIn("经典 3×3", details["summary"])
        self.assertNotIn("last_move", details)
        self.assertNotIn("pvp", details)
        self.assertEqual(details["recent_moves"], [])

        self.act(data, 0, 0, "h")
        details = game.scene_details(game.public(data))
        self.assertEqual(details["status"], "playing")
        self.assertEqual(details["next"], "ai")
        self.assertEqual(details["move_count"], 1)
        self.assertIn("轮到AI伙伴", details["summary"])
        self.assertIn("最近一手", details["summary"])
        self.assertIn("第 1 行第 1 列的点向右", details["summary"])
        last = details["last_move"]
        self.assertEqual((last["row"], last["col"], last["dir"]), (0, 0, "h"))
        self.assertEqual(last["actor"], "human")
        self.assertEqual(last["label"], "第 1 行第 1 列的点向右")
        self.assertEqual([move["actor"] for move in details["recent_moves"]], ["human"])

    async def test_scene_details_after_ai_reply(self):
        game, data = self.game, self.solo()
        self.act(data, 0, 0, "h")
        await game.ai_turn(data, random.Random(1), None)
        details = game.scene_details(game.public(data))
        self.assertEqual(details["next"], "human")
        self.assertIn("轮到用户", details["summary"])
        self.assertEqual(len(details["recent_moves"]), 2)
        self.assertEqual([m["actor"] for m in details["recent_moves"]], ["human", "ai"])
        self.assertEqual(details["last_move"]["actor"], "ai")
        self.assertEqual(details["move_count"], 2)

    def test_scene_details_terminal_variants(self):
        game = self.game
        claims = self.classic_last_box_claims()
        won = self.endgame("classic", (2, 2), (3, 2, "h"), claims, next_side="human")
        self.act(won, 3, 2, "h")
        details = game.scene_details(game.public(won))
        self.assertEqual(details["status"], "user_won")
        self.assertIn("用户（金线）以 5 : 4 赢下这局", details["summary"])
        self.assertIn("最近一手", details["summary"])

        draw = self.endgame("expert", (3, 3), (4, 3, "h"),
                            self.expert_last_box_claims(7), next_side="human")
        self.act(draw, 4, 3, "h")
        details = game.scene_details(game.public(draw))
        self.assertEqual(details["status"], "draw")
        self.assertIn("双方 8 : 8，和棋", details["summary"])

        stopped = self.solo()
        self.act(stopped, 0, 0, "h")
        game.concede(stopped)
        details = game.scene_details(game.public(stopped))
        self.assertEqual(details["status"], "stopped")
        self.assertIn("未分胜负", details["summary"])

    async def test_scene_details_bot_won_uses_ai_wording(self):
        claims = self.classic_last_box_claims()
        data = self.endgame("classic", (2, 2), (3, 2, "h"), claims, next_side="ai")
        await self.game.ai_turn(data, random.Random(1), None)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["status"], "bot_won")
        self.assertIn("AI伙伴（墨绿线）以 5 : 4 赢下这局", details["summary"])
        self.assertEqual(details["next"], "human")

    def test_scene_details_robust_to_garbage(self):
        game = self.game
        self.assertIsNone(game.scene_details(None))
        self.assertIsNone(game.scene_details({}))
        self.assertIsNone(game.scene_details([]))
        partial = game.scene_details({"pvp": True, "status": "draw", "move_count": 42})
        self.assertEqual(partial["status"], "draw")
        self.assertIn("和棋", partial["summary"])
        self.assertEqual(partial["scores"], {"human": 0, "ai": 0})
        for raw in (
            {"status": "weird", "next": "x", "scores": "bad", "owners": 5, "moves": [None, 3],
             "last_move": {"row": "x"}, "difficulty": "??", "move_count": "many"},
            {"size": 4, "status": "playing", "scores": {"human": True, "ai": -1},
             "boxes_claimed": "x", "last_event": "nope"},
        ):
            with self.subTest(raw=raw):
                details = game.scene_details(raw)
                self.assertIsInstance(details["summary"], str)
                self.assertIn(details["status"], STATUSES)
                self.assertIn(details["next"], ("human", "ai"))
                json.dumps(details, ensure_ascii=False)

    def test_public_json_serializable_at_every_stage(self):
        game, data = self.game, self.solo()
        stages = []
        stages.append(game.public(data))
        game.advance(data, {"action": "level", "value": "expert"}, random.Random(1))
        stages.append(game.public(data))
        self.act(data, 0, 0, "h")
        stages.append(game.public(data))
        self.act(data, 0, 1, "h")
        stages.append(game.public(data))
        game.concede(data)
        stages.append(game.public(data))
        for view in stages:
            encoded = json.dumps(view, ensure_ascii=False)
            self.assertEqual(json.loads(encoded), view)

    def test_event_seq_and_last_event_types(self):
        game, data = self.game, self.solo()
        self.assertEqual(data["last_event"]["type"], "start")
        self.assertEqual(data["event_seq"], 0)
        game.advance(data, {"action": "level", "value": "expert"}, random.Random(1))
        self.assertEqual(data["last_event"]["type"], "level")
        self.assertEqual(data["last_event"]["seq"], 1)
        self.act(data, 0, 0, "h")
        self.assertEqual(data["last_event"]["type"], "line")
        self.assertEqual(data["last_event"]["seq"], 2)
        self.assertEqual(data["event_seq"], 2)
        game.concede(data)
        self.assertEqual(data["last_event"]["type"], "stopped")
        self.assertEqual(data["last_event"]["seq"], 3)
        self.assertEqual(game.public(data)["last_event"]["type"], "stopped")
        self.assertEqual(game.public(data)["last_event"]["seq"], 3)

    def test_state_is_json_roundtrippable_and_playable(self):
        game, data = self.game, self.solo()
        self.act(data, 0, 0, "h")
        restored = json.loads(json.dumps(data, ensure_ascii=False))
        self.assertEqual(restored, data)
        turn = game.advance(restored, {"row": 0, "col": 1, "dir": "h"}, random.Random(1))
        # Solo: seat 1 (AI) may not move through advance, even after a reload.
        self.assertIn("等我走完", turn.facts)
        self.assertEqual(restored["next"], "ai")
        turn = asyncio.run(game.ai_turn(restored, random.Random(1), None))
        self.assertFalse(turn.finished)
        self.assertEqual(restored["next"], "human")
        self.assertEqual(len(restored["moves"]), 2)
        self.assertEqual(game.public(restored)["move_count"], 2)

    async def test_public_after_ai_turn_contains_ai_move(self):
        game, data = self.game, self.solo()
        self.act(data, 0, 0, "h")
        turn = await game.ai_turn(data, random.Random(1), None)
        self.assertIn("我在", turn.facts)
        view = game.public(data)
        self.assertEqual(view["last_move"]["player"], 2)
        self.assertEqual(view["last_move"]["seat"], 1)
        self.assertEqual(view["last_event"]["seat"], 1)
        self.assertEqual(view["move_count"], 2)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["status"], "playing")
        self.assertTrue(any(view["h"][r][c] == 2 for r in range(4) for c in range(3))
                        or any(view["v"][r][c] == 2 for r in range(3) for c in range(4)))
        self.assertIn("轮到你了", turn.facts)

    def test_solo_opening_switches_with_difficulty(self):
        game = self.game
        expert = self.solo("expert")
        opening = game.opening(expert).facts
        for phrase in ("挑战 4×4", "4×4 个方框", "5×5 个点", "40 条边", "你执金线先手"):
            self.assertIn(phrase, opening)
        self.assertIn("挑战 4×4", game.instructions(expert))
        self.assertIn("40 条边", game.instructions(expert))
        self.assertNotIn("24 条边", opening)

    def test_pvp_scene_and_hint_never_expose_search_internals(self):
        game = self.game
        data = self.pvp()
        data["ai_debug"] = {"nodes": 2600, "search": "secret"}
        data["search"] = "hidden-tree"
        hint = game.hint(data)
        view = game.public(data)
        details = game.scene_details(view)
        serialized = json.dumps({"hint": hint.facts, "view": view, "details": details},
                                ensure_ascii=False)
        for leaked in ("ai_debug", "hidden-tree", "secret", "2600"):
            self.assertNotIn(leaked, serialized)
        self.assertNotIn("nodes", hint.facts)


WEB_ROOT = Path(__file__).resolve().parents[1] / "web"


class DotsBoxesFrontendWiringTests(unittest.TestCase):
    """Static wiring checks for the browser renderer and its stylesheet."""

    @classmethod
    def setUpClass(cls):
        cls.js = (WEB_ROOT / "games" / "dots-boxes.js").read_text(encoding="utf-8")
        cls.css = (WEB_ROOT / "games-dots-boxes.css").read_text(encoding="utf-8")
        cls.html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")

    def test_web_assets_exist_and_index_links_the_game_stylesheet(self):
        self.assertTrue((WEB_ROOT / "games" / "dots-boxes.js").is_file())
        self.assertTrue((WEB_ROOT / "games-dots-boxes.css").is_file())
        self.assertIn('<link rel="stylesheet" href="./assets/games-dots-boxes.css">', self.html)
        # Keep the renderer importable the same way as every other game module.
        self.assertIn('from "../ui.js"', self.js)
        self.assertIn("export function render", self.js)

    def test_every_db_class_used_by_js_has_a_matching_css_rule(self):
        js_classes = set(re.findall(r"\bdb-[a-z0-9-]+", self.js))
        css_classes = set(re.findall(r"\.(db-[a-z0-9-]+)", self.css))
        self.assertGreaterEqual(len(js_classes), 30)
        self.assertEqual(sorted(js_classes - css_classes), [])
        self.assertEqual(sorted(css_classes - js_classes), [])

    def test_frontend_contract_hooks_and_safety(self):
        for token in ('"db-stage"', '"db-edge db-edge-h"', '"db-edge db-edge-v"',
                      '"db-level"', '"db-box"', '"db-box-mark"', '"db-dot"', "api.move(",
                      "dataset.row", "dataset.col", "dataset.dir", "dataset.owner",
                      "dataset.level", "dataset.player",
                      "dataset.difficulty", "dataset.status", "dataset.size",
                      "dataset.myTurn", "dataset.spectator", "dataset.started",
                      "prefers-reduced-motion", "is-drawn", "is-claimed", "is-last"):
            self.assertIn(token, self.js, token)
        for token in (".db-stage", ".db-edge", ".db-level", ".db-box", ".db-dot",
                      "@container", "prefers-reduced-motion: reduce"):
            self.assertIn(token, self.css, token)
        # Only api.move is used for gameplay; no extra hint/pause/again buttons,
        # no HTML injection and no external assets or CDNs.
        self.assertEqual(self.js.count("api.move("), 2)
        self.assertNotIn("api.action", self.js)
        self.assertNotIn("innerHTML", self.js)
        self.assertNotIn("document.write", self.js)
        for bad in ("http://", "https://", "cdn.", "@import", "url(http"):
            self.assertNotIn(bad, self.js, bad)
            self.assertNotIn(bad, self.css, bad)


if __name__ == "__main__":
    unittest.main()
