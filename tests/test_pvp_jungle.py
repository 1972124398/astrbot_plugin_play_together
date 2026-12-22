"""斗兽棋双人（PvP）规则测试：data["pvp"]=True 时席 0 红方 / 席 1 蓝方。

契约要点：
* ``next == "human"`` = 席 0 红方（下方先手），``next == "ai"`` = 席 1 蓝方（上方后手）。
* 双方都通过 ``advance`` 落子；非当前方的 payload 与非法走法都不改状态。
* 吃子、陷阱、跳河、进穴、吃光、无步判负对两方都生效；结果仍是
  ``user_won``（席 0 胜）/ ``bot_won``（席 1 胜）/ ``draw``。
* 认输：当前方 forfeit，对方胜；已终局不覆盖。``ai_delay`` 恒为 None，
  ``ai_turn`` 安全返回且不代走。``opening``/``public``/``scene_details`` 对
  双方使用中性的红/蓝与席名文案，不带“伙伴”AI 角色扮演。
* solo（无 pvp 标记或 pvp=False）行为保持原样。
"""

import asyncio
import copy
import json
import random
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.jungle_chess import (
    AI,
    COLS,
    HUMAN,
    ROWS,
    JungleChessGame,
)

# 与 test_jungle_chess.PUBLIC_KEYS 保持一致；PvP 额外多出 pvp / seat_names。
PUBLIC_KEYS = {
    "rules_version", "board", "next", "move_count", "last_move", "history", "status",
    "legal_moves", "in_trap", "winning_reason", "piece_counts", "rules", "coordinates",
}
PVP_PUBLIC_KEYS = PUBLIC_KEYS | {"pvp", "seat_names"}
COORDINATES = "ABCDEFG"
NAMES = ("红方甲", "蓝方乙")


async def no_model(*args, **kwargs):
    raise AssertionError("PvP 斗兽棋不得请求模型")


class NoRandom:
    """访问任意属性即失败：证明这条路径完全不碰 rng。"""

    def __getattr__(self, name):
        raise AssertionError(f"rng must not be touched (accessed {name!r})")


class PvpJungleBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.game = JungleChessGame()
        self.rng = random.Random(7)

    # ---------------------------------------------------------------- builders
    def empty(self):
        return [[None] * COLS for _ in range(ROWS)]

    def board_of(self, *spec):
        board = self.empty()
        for side, kind, r, c in spec:
            board[r][c] = {"side": side, "kind": kind}
        return board

    def state_of(self, *spec, next_turn=HUMAN, status="playing", reason="", pvp=True,
                 names=None):
        data = self.game.start({}, random.Random(1))
        data["board"] = self.board_of(*spec)
        data["next"] = next_turn
        data["status"] = status
        data["winning_reason"] = reason
        if pvp:
            data["pvp"] = True
            data["seat_names"] = list(NAMES if names is None else names)
        else:
            data["pvp"] = False
        return data

    def initial_pvp(self):
        data = self.game.start({}, random.Random(1))
        data["pvp"] = True
        data["seat_names"] = list(NAMES)
        return data

    def payload(self, source, target):
        return {"from": list(source), "to": list(target)}

    def legal(self, data, side):
        return self.game.generate_moves(data["board"], side)

    def assert_rejected(self, data, payload, *keywords, rng=None):
        """非法/越席 payload：不改状态、不碰 rng、不结束、给出中性说明。"""
        rng = rng or self.rng
        before = copy.deepcopy(data)
        rng_state = rng.getstate()
        turn = self.game.advance(data, payload, rng)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.facts)
        for keyword in keywords:
            self.assertIn(keyword, turn.facts)
        self.assertEqual(data, before)
        self.assertEqual(rng.getstate(), rng_state)
        return turn

    def assert_neutral_pvp_text(self, text):
        for forbidden in ("伙伴", "AI伙伴"):
            self.assertNotIn(forbidden, text)

    def assert_move_from_hint(self, data, text, side):
        """从 hint 文案中取前两个坐标，确认是当前方合法走法且可被 advance 接受。"""
        found = re.findall(r"[A-G][1-9]", text)
        self.assertGreaterEqual(len(found), 2, text)
        source, target = found[0], found[1]
        move = (
            int(source[1]) - 1, COORDINATES.index(source[0]),
            int(target[1]) - 1, COORDINATES.index(target[0]),
        )
        self.assertIn(move, self.legal(data, side))
        replay = copy.deepcopy(data)
        accepted = self.game.advance(replay, self.payload(move[:2], move[2:]), self.rng)
        self.assertFalse(accepted.finished)
        self.assertEqual(replay["moves"][-1]["side"], side)
        self.assertEqual(replay["moves"][-1]["from"] + replay["moves"][-1]["to"], list(move))
        self.assertEqual(data["moves"], copy.deepcopy(replay["moves"][:-1]))
        return move


# ===========================================================================
# 双席落子与轮换
# ===========================================================================
class PvpTurnTests(PvpJungleBase):
    def test_red_seat0_opening_is_accepted_and_toggles_to_blue(self):
        data = self.initial_pvp()
        self.assertEqual(data["next"], HUMAN)
        turn = self.game.advance(data, self.payload((6, 0), (5, 0)), NoRandom())
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["next"], AI)
        self.assertEqual(data["moves"][-1]["side"], HUMAN)
        self.assertEqual(data["moves"][-1]["from"] + data["moves"][-1]["to"], [6, 0, 5, 0])
        self.assertEqual(data["board"][5][0], {"side": HUMAN, "kind": "elephant"})
        self.assertIsNone(data["board"][6][0])
        # pvp / seat_names 是 core 注入的，game 不得丢失或改写。
        self.assertIs(data["pvp"], True)
        self.assertEqual(data["seat_names"], list(NAMES))
        self.assertIn("红方甲", turn.facts)
        self.assertIn("蓝方乙", turn.facts)
        self.assertIn("轮到", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)

    def test_blue_seat1_reply_is_accepted_and_toggles_back(self):
        data = self.initial_pvp()
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        self.assertEqual(data["next"], AI)
        turn = self.game.advance(data, self.payload((0, 0), (1, 0)), NoRandom())
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["moves"][-1]["side"], AI)
        self.assertEqual(data["moves"][-1]["from"] + data["moves"][-1]["to"], [0, 0, 1, 0])
        self.assertEqual(data["board"][1][0], {"side": AI, "kind": "lion"})
        self.assertIsNone(data["board"][0][0])
        self.assertIs(data["pvp"], True)
        self.assertEqual(data["seat_names"], list(NAMES))
        self.assertIn("蓝方乙", turn.facts)
        self.assertIn("红方甲", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)

    def test_both_seats_alternate_for_many_moves(self):
        data = self.initial_pvp()
        script = [
            (HUMAN, (8, 6), (8, 5)),  # 红狮 G9 -> F9
            (AI, (0, 6), (1, 6)),     # 蓝虎 G1 -> G2
            (HUMAN, (8, 5), (8, 4)),  # 红狮 F9 -> E9（自家陷阱）
            (AI, (1, 5), (1, 4)),     # 蓝猫 F2 -> E2
            (HUMAN, (8, 4), (8, 5)),  # 红狮 E9 -> F9
            (AI, (1, 6), (0, 6)),     # 蓝虎 G2 -> G1
        ]
        for index, (side, source, target) in enumerate(script):
            with self.subTest(index=index, side=side):
                self.assertEqual(data["next"], side)
                turn = self.game.advance(data, self.payload(source, target), NoRandom())
                self.assertFalse(turn.finished, turn.facts)
                self.assertEqual(data["moves"][-1]["side"], side)
                self.assertEqual(data["moves"][-1]["from"] + data["moves"][-1]["to"],
                                 list(source) + list(target))
                self.assertEqual(data["next"], AI if side == HUMAN else HUMAN)
                self.assertEqual(len(data["moves"]), index + 1)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["pvp"], True)
        self.assertEqual(data["seat_names"], list(NAMES))

    def test_pvp_state_is_serializable_and_keeps_injected_flags(self):
        data = self.initial_pvp()
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        loaded = json.loads(json.dumps(data, ensure_ascii=False))
        self.assertIs(loaded["pvp"], True)
        self.assertEqual(loaded["seat_names"], list(NAMES))
        # 读档后蓝方仍可正常走。
        turn = self.game.advance(loaded, self.payload((0, 0), (1, 0)), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(loaded["next"], HUMAN)

    def test_finished_pvp_game_ignores_further_advance(self):
        for next_turn, winner in ((HUMAN, "user_won"), (AI, "bot_won")):
            with self.subTest(winner=winner):
                source = (1, 3) if winner == "user_won" else (7, 3)
                target = (0, 3) if winner == "user_won" else (8, 3)
                kind = "lion"
                data = self.state_of(
                    (HUMAN if winner == "user_won" else AI, kind, *source),
                    (AI if winner == "user_won" else HUMAN, "elephant", 2, 6),
                    (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6),
                    next_turn=next_turn,
                )
                self.game.advance(data, self.payload(source, target), self.rng)
                self.assertEqual(data["status"], winner)
                before = copy.deepcopy(data)
                turn = self.game.advance(data, self.payload(source, target), self.rng)
                self.assertFalse(turn.finished)
                self.assertEqual(data, before)
                # 双方都尝试被拒绝后仍保持终局结果。
                again = self.game.concede(data)
                self.assertTrue(again.finished)
                self.assertEqual(again.outcome, winner)
                self.assertEqual(data, before)


# ===========================================================================
# 越席/非法 payload 不改状态
# ===========================================================================
class PvpRejectionTests(PvpJungleBase):
    def test_red_turn_rejects_blue_payload_without_mutation(self):
        data = self.initial_pvp()
        turn = self.assert_rejected(data, self.payload((0, 0), (1, 0)), "蓝方", "红方")
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("伙伴", turn.facts)

    def test_blue_turn_rejects_red_payload_without_mutation(self):
        data = self.initial_pvp()
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        self.assertEqual(data["next"], AI)
        turn = self.assert_rejected(data, self.payload((8, 6), (8, 5)), "红方", "蓝方")
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("伙伴", turn.facts)

    def test_malformed_payload_is_rejected_for_both_sides(self):
        data = self.initial_pvp()
        for payload in ("garbage", "{}", {"from": [9, 0], "to": [5, 0]},
                        {"from": [6, 0], "to": [5, 0], "extra": 1}, None, 42):
            with self.subTest(turn="red", payload=payload):
                self.assert_rejected(data, payload, "没看懂")
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        for payload in ("garbage", "{}", {"from": [9, 0], "to": [5, 0]}):
            with self.subTest(turn="blue", payload=payload):
                self.assert_rejected(data, payload, "没看懂")

    def test_illegal_geometry_is_rejected_for_both_sides(self):
        data = self.initial_pvp()
        self.assert_rejected(data, self.payload((6, 6), (5, 5)), "斜走")
        self.assert_rejected(data, self.payload((6, 2), (4, 2)), "走一格")
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        self.assert_rejected(data, self.payload((2, 4), (3, 3)), "斜走")
        self.assert_rejected(data, self.payload((0, 0), (3, 0)), "隔空")

    def test_own_piece_own_den_and_blocked_jump_rejected_for_blue(self):
        data = self.initial_pvp()
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        # 蓝方吃自己的子、走进自己的兽穴。
        self.assert_rejected(data, self.payload((0, 0), (1, 1)), "自己的棋子")
        den = self.state_of(
            (AI, "cat", 0, 2), (AI, "dog", 2, 0), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.assert_rejected(den, self.payload((0, 2), (0, 3)), "自己的兽穴")
        # 蓝方狮/虎跳河被水中的红鼠挡住。
        data = self.state_of(
            (AI, "tiger", 2, 1), (HUMAN, "rat", 4, 1),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.assert_rejected(data, self.payload((2, 1), (6, 1)), "河中有鼠挡路")
        data = self.state_of(
            (AI, "lion", 4, 0), (HUMAN, "rat", 4, 2),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.assert_rejected(data, self.payload((4, 0), (4, 3)), "河中有鼠挡路")

    def test_rank_and_water_rejections_work_for_blue(self):
        data = self.state_of(
            (AI, "cat", 2, 2), (HUMAN, "lion", 2, 3),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.assert_rejected(data, self.payload((2, 2), (2, 3)), "等级比对方低")
        data = self.state_of(
            (AI, "dog", 2, 2), (HUMAN, "dog", 2, 3),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.assert_rejected(data, self.payload((2, 2), (2, 3)), "同等级")
        data = self.state_of(
            (AI, "elephant", 2, 2), (HUMAN, "rat", 2, 3),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.assert_rejected(data, self.payload((2, 2), (2, 3)), "象不能吃鼠")
        # 蓝象不能下水。
        data = self.state_of(
            (AI, "elephant", 2, 1), (HUMAN, "cat", 8, 6),
            (AI, "cat", 0, 6), next_turn=AI,
        )
        self.assert_rejected(data, self.payload((2, 1), (3, 1)), "只有鼠能进入河流")
        # 水中的蓝鼠不能吃岸上的红子。
        data = self.state_of(
            (AI, "rat", 3, 1), (HUMAN, "cat", 3, 0),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.assert_rejected(data, self.payload((3, 1), (3, 0)), "水中的鼠不能捕食岸上的棋子")

    def test_red_turn_rejects_blue_den_style_shortcut(self):
        # 红方回合里伪造一个蓝方进红方兽穴的 payload，也不得被接受。
        data = self.state_of(
            (AI, "lion", 7, 3), (HUMAN, "elephant", 6, 0),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=HUMAN,
        )
        self.assert_rejected(data, self.payload((7, 3), (8, 3)), "蓝方", "红方")


# ===========================================================================
# 吃子、陷阱、河流、跳河对两方生效
# ===========================================================================
class PvpRulesTests(PvpJungleBase):
    def test_higher_rank_capture_works_for_both_sides(self):
        # 红方狮吃蓝方狼。
        data = self.state_of(
            (HUMAN, "lion", 2, 2), (AI, "wolf", 2, 3),
            (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6), next_turn=HUMAN,
        )
        turn = self.game.advance(data, self.payload((2, 2), (2, 3)), NoRandom())
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], AI)
        self.assertEqual(data["moves"][-1]["side"], HUMAN)
        self.assertEqual(data["moves"][-1]["captured"], "wolf")
        self.assertEqual(data["board"][2][3], {"side": HUMAN, "kind": "lion"})
        self.assertIsNone(data["board"][2][2])
        self.assertEqual(self.game.public(data)["piece_counts"], {"human": 2, "ai": 1})

        # 蓝方狮吃红方狼。
        data = self.state_of(
            (AI, "lion", 2, 2), (HUMAN, "wolf", 2, 3),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        turn = self.game.advance(data, self.payload((2, 2), (2, 3)), NoRandom())
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["moves"][-1]["side"], AI)
        self.assertEqual(data["moves"][-1]["captured"], "wolf")
        self.assertEqual(data["board"][2][3], {"side": AI, "kind": "lion"})
        self.assertIsNone(data["board"][2][2])
        view = self.game.public(data)
        self.assertEqual(view["piece_counts"], {"human": 1, "ai": 2})
        self.assertEqual(view["next"], HUMAN)
        self.assertTrue(view["legal_moves"])
        self.assertTrue(all(data["board"][item["from"][0]][item["from"][1]]["side"] == HUMAN
                            for item in view["legal_moves"]))

    def test_blue_rat_can_take_red_elephant_and_red_rat_can_take_blue_elephant(self):
        data = self.state_of(
            (AI, "rat", 2, 2), (HUMAN, "elephant", 2, 3),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        turn = self.game.advance(data, self.payload((2, 2), (2, 3)), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["moves"][-1]["captured"], "elephant")
        self.assertEqual(data["next"], HUMAN)
        data = self.state_of(
            (HUMAN, "rat", 2, 2), (AI, "elephant", 2, 3),
            (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6), next_turn=HUMAN,
        )
        turn = self.game.advance(data, self.payload((2, 2), (2, 3)), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["moves"][-1]["captured"], "elephant")
        self.assertEqual(data["next"], AI)

    def test_red_piece_in_blue_trap_can_be_eaten_by_blue(self):
        data = self.state_of(
            (HUMAN, "cat", 2, 3), (AI, "rat", 1, 2),
            (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6), next_turn=HUMAN,
        )
        turn = self.game.advance(data, self.payload((2, 3), (1, 3)), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], AI)
        view = self.game.public(data)
        self.assertEqual(view["in_trap"], [{"at": [1, 3], "side": HUMAN, "kind": "cat"}])
        self.assertEqual([item["from"] for item in view["legal_moves"] if item["to"] == [1, 3]],
                         [[1, 2]])
        # 蓝鼠（1 级）可以吃掉踩在蓝方陷阱里的红猫（视为 0 级）。
        turn = self.game.advance(data, self.payload((1, 2), (1, 3)), NoRandom())
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["moves"][-1]["side"], AI)
        self.assertEqual(data["moves"][-1]["captured"], "cat")
        self.assertEqual(data["board"][1][3], {"side": AI, "kind": "rat"})
        self.assertEqual(self.game.public(data)["in_trap"], [])

    def test_blue_piece_in_red_trap_can_be_eaten_by_red(self):
        data = self.state_of(
            (AI, "wolf", 6, 3), (HUMAN, "cat", 7, 2),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        turn = self.game.advance(data, self.payload((6, 3), (7, 3)), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], HUMAN)
        view = self.game.public(data)
        self.assertEqual(view["in_trap"], [{"at": [7, 3], "side": AI, "kind": "wolf"}])
        self.assertEqual([item["from"] for item in view["legal_moves"] if item["to"] == [7, 3]],
                         [[7, 2]])
        # 红猫（2 级）可以吃掉踩在红方陷阱里的蓝狼（视为 0 级）。
        turn = self.game.advance(data, self.payload((7, 2), (7, 3)), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], AI)
        self.assertEqual(data["moves"][-1]["side"], HUMAN)
        self.assertEqual(data["moves"][-1]["captured"], "wolf")
        self.assertEqual(self.game.public(data)["in_trap"], [])

    def test_trapped_piece_cannot_capture_for_either_side(self):
        # 红猫踩在蓝方陷阱里，不能吃旁边的蓝猫。
        data = self.state_of(
            (HUMAN, "cat", 1, 3), (AI, "cat", 1, 2),
            (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6), next_turn=HUMAN,
        )
        self.assert_rejected(data, self.payload((1, 3), (1, 2)), "陷阱")
        # 蓝狼踩在红方陷阱里，不能吃旁边的红猫。
        data = self.state_of(
            (AI, "wolf", 7, 3), (HUMAN, "cat", 7, 2),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.assert_rejected(data, self.payload((7, 3), (7, 2)), "陷阱")

    def test_blue_rat_enters_and_swims_in_river(self):
        data = self.state_of(
            (AI, "rat", 2, 1), (AI, "cat", 0, 6),
            (HUMAN, "cat", 8, 6), (HUMAN, "dog", 7, 5), next_turn=AI,
        )
        turn = self.game.advance(data, self.payload((2, 1), (3, 1)), NoRandom())
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["board"][3][1], {"side": AI, "kind": "rat"})
        self.assertIsNone(data["board"][2][1])
        turn = self.game.advance(data, self.payload((8, 6), (8, 5)), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], AI)
        turn = self.game.advance(data, self.payload((3, 1), (4, 1)), NoRandom())
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["board"][4][1], {"side": AI, "kind": "rat"})
        self.assertEqual(data["moves"][-1]["kind"], "rat")
        self.assertFalse(data["moves"][-1]["jump"])

    def test_two_rats_in_water_can_capture_each_other_for_blue(self):
        data = self.state_of(
            (AI, "rat", 3, 1), (HUMAN, "rat", 3, 2),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        turn = self.game.advance(data, self.payload((3, 1), (3, 2)), NoRandom())
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["moves"][-1]["captured"], "rat")
        self.assertEqual(data["board"][3][2], {"side": AI, "kind": "rat"})
        self.assertEqual(self.game.public(data)["piece_counts"], {"human": 1, "ai": 2})

    def test_land_piece_cannot_capture_blue_rat_in_water(self):
        data = self.state_of(
            (HUMAN, "cat", 3, 0), (AI, "rat", 3, 1),
            (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6), next_turn=HUMAN,
        )
        self.assert_rejected(data, self.payload((3, 0), (3, 1)), "岸上的棋子不能捕食水中的鼠")

    def test_blue_lion_jumps_river_and_captures(self):
        data = self.state_of(
            (AI, "lion", 4, 0), (HUMAN, "wolf", 4, 3),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        turn = self.game.advance(data, self.payload((4, 0), (4, 3)), NoRandom())
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["moves"][-1]["side"], AI)
        self.assertTrue(data["moves"][-1]["jump"])
        self.assertEqual(data["moves"][-1]["captured"], "wolf")
        self.assertEqual(data["board"][4][3], {"side": AI, "kind": "lion"})
        self.assertIsNone(data["board"][4][0])
        view = self.game.public(data)
        self.assertEqual(view["next"], HUMAN)
        self.assertTrue(view["legal_moves"])
        self.assertTrue(all(data["board"][item["from"][0]][item["from"][1]]["side"] == HUMAN
                            for item in view["legal_moves"]))

    def test_blue_tiger_jumps_river_to_empty_bank(self):
        data = self.state_of(
            (AI, "tiger", 2, 1), (AI, "cat", 0, 6),
            (HUMAN, "cat", 8, 6), (HUMAN, "rat", 6, 6), next_turn=AI,
        )
        self.assertIn((2, 1, 6, 1), self.legal(data, AI))
        turn = self.game.advance(data, self.payload((2, 1), (6, 1)), NoRandom())
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], HUMAN)
        self.assertTrue(data["moves"][-1]["jump"])
        self.assertEqual(data["board"][6][1], {"side": AI, "kind": "tiger"})
        self.assertIsNone(data["board"][2][1])

    def test_blue_tiger_jump_is_blocked_by_red_rat_in_water(self):
        data = self.state_of(
            (AI, "tiger", 2, 1), (HUMAN, "rat", 4, 1),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.assertNotIn((2, 1, 6, 1), self.legal(data, AI))
        self.assert_rejected(data, self.payload((2, 1), (6, 1)), "河中有鼠挡路")


# ===========================================================================
# 终局结果：进穴 / 吃光 / 无步
# ===========================================================================
class PvpOutcomeTests(PvpJungleBase):
    def test_red_enters_blue_den_wins_for_seat0(self):
        data = self.state_of(
            (HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6),
            (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6), next_turn=HUMAN,
        )
        turn = self.game.advance(data, self.payload((1, 3), (0, 3)), NoRandom())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(turn.feeling, "playful")
        self.assertTrue(turn.generated)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["winning_reason"], "den")
        self.assertEqual(data["next"], AI)
        self.assertEqual(data["board"][0][3], {"side": HUMAN, "kind": "lion"})
        self.assertIsNone(data["board"][1][3])
        self.assertEqual(data["moves"][-1]["side"], HUMAN)
        self.assertEqual(data["moves"][-1]["from"] + data["moves"][-1]["to"], [1, 3, 0, 3])
        self.assertIn("红方甲", turn.facts)
        self.assertIn("蓝方乙", turn.facts)
        self.assertIn("兽穴", turn.facts)
        self.assertIn("赢", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["winning_reason"], "den")
        self.assertEqual(view["legal_moves"], [])

    def test_blue_enters_red_den_wins_for_seat1(self):
        data = self.state_of(
            (AI, "lion", 7, 3), (HUMAN, "elephant", 6, 0),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        turn = self.game.advance(data, self.payload((7, 3), (8, 3)), NoRandom())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["winning_reason"], "den")
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["board"][8][3], {"side": AI, "kind": "lion"})
        self.assertIsNone(data["board"][7][3])
        self.assertEqual(data["moves"][-1]["side"], AI)
        self.assertIn("蓝方乙", turn.facts)
        self.assertIn("红方甲", turn.facts)
        self.assertIn("兽穴", turn.facts)
        self.assertIn("赢", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["winning_reason"], "den")
        self.assertEqual(view["next"], HUMAN)
        self.assertEqual(view["legal_moves"], [])

    def test_blue_rat_can_win_by_entering_red_den(self):
        data = self.state_of(
            (AI, "rat", 7, 3), (HUMAN, "elephant", 6, 0),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        turn = self.game.advance(data, self.payload((7, 3), (8, 3)), self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["winning_reason"], "den")

    def test_red_wins_by_capturing_last_blue_piece(self):
        data = self.state_of((HUMAN, "lion", 2, 2), (AI, "rat", 2, 3), next_turn=HUMAN)
        turn = self.game.advance(data, self.payload((2, 2), (2, 3)), NoRandom())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["winning_reason"], "capture_all")
        self.assertEqual(data["next"], AI)
        self.assertEqual(data["moves"][-1]["captured"], "rat")
        self.assertEqual(data["moves"][-1]["side"], HUMAN)
        self.assertIn("吃光", turn.facts)
        self.assertIn("红方甲", turn.facts)
        self.assertIn("赢", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)

    def test_blue_wins_by_capturing_last_red_piece(self):
        data = self.state_of((AI, "lion", 2, 2), (HUMAN, "cat", 2, 3), next_turn=AI)
        turn = self.game.advance(data, self.payload((2, 2), (2, 3)), NoRandom())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["winning_reason"], "capture_all")
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["moves"][-1]["captured"], "cat")
        self.assertEqual(data["moves"][-1]["side"], AI)
        self.assertIn("吃光", turn.facts)
        self.assertIn("蓝方乙", turn.facts)
        self.assertIn("赢", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)

    def test_red_wins_when_blue_has_no_moves_after_red_move(self):
        data = self.state_of(
            (AI, "elephant", 2, 1),
            (HUMAN, "rat", 1, 1), (HUMAN, "rat", 2, 0), (HUMAN, "rat", 2, 2),
            (HUMAN, "cat", 8, 6), next_turn=HUMAN,
        )
        self.assertEqual(self.legal(data, AI), [])
        turn = self.game.advance(data, self.payload((8, 6), (8, 5)), NoRandom())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["winning_reason"], "no_moves")
        self.assertEqual(data["next"], AI)
        self.assertEqual(data["moves"][-1]["side"], HUMAN)
        self.assertIn("没有合法的走法", turn.facts)
        self.assertIn("蓝方乙", turn.facts)
        self.assertIn("红方甲", turn.facts)
        self.assertIn("赢", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)

    def test_blue_wins_when_red_has_no_moves_after_blue_move(self):
        data = self.state_of(
            (HUMAN, "elephant", 6, 1),
            (AI, "rat", 6, 0), (AI, "rat", 6, 2), (AI, "rat", 7, 1),
            (AI, "cat", 0, 6), next_turn=AI,
        )
        self.assertEqual(self.legal(data, HUMAN), [])
        turn = self.game.advance(data, self.payload((0, 6), (0, 5)), NoRandom())
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["winning_reason"], "no_moves")
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["moves"][-1]["side"], AI)
        self.assertIn("没有合法的走法", turn.facts)
        self.assertIn("红方甲", turn.facts)
        self.assertIn("蓝方乙", turn.facts)
        self.assertIn("赢", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)

    def test_red_already_without_moves_loses_when_submitting(self):
        data = self.state_of(
            (HUMAN, "elephant", 6, 1),
            (AI, "rat", 6, 0), (AI, "rat", 6, 2), (AI, "rat", 7, 1),
            (AI, "cat", 0, 6), next_turn=HUMAN,
        )
        self.assertEqual(self.legal(data, HUMAN), [])
        before_board = copy.deepcopy(data["board"])
        rng_state = self.rng.getstate()
        turn = self.game.advance(data, "not even json", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["winning_reason"], "no_moves")
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["board"], before_board)
        self.assertEqual(data["moves"], [])
        self.assertEqual(self.rng.getstate(), rng_state)
        self.assertIn("没有合法的走法", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)

    def test_blue_already_without_moves_loses_when_submitting(self):
        data = self.state_of(
            (AI, "elephant", 2, 1),
            (HUMAN, "rat", 1, 1), (HUMAN, "rat", 2, 0), (HUMAN, "rat", 2, 2),
            (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.assertEqual(self.legal(data, AI), [])
        before_board = copy.deepcopy(data["board"])
        rng_state = self.rng.getstate()
        turn = self.game.advance(data, "not even json", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["winning_reason"], "no_moves")
        self.assertEqual(data["next"], AI)
        self.assertEqual(data["board"], before_board)
        self.assertEqual(data["moves"], [])
        self.assertEqual(self.rng.getstate(), rng_state)
        self.assertIn("没有合法的走法", turn.facts)
        self.assertIn("蓝方乙", turn.facts)
        self.assertIn("红方甲", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)

    def test_den_entry_has_priority_over_capture_all_in_pvp(self):
        data = self.state_of((HUMAN, "lion", 1, 3), (AI, "rat", 0, 3), next_turn=HUMAN)
        turn = self.game.place(data, (1, 3, 0, 3), HUMAN)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["winning_reason"], "den")
        self.assertEqual(data["moves"][-1]["captured"], "rat")


# ===========================================================================
# 认输 / hint / ai_delay / ai_turn
# ===========================================================================
class PvpHookTests(PvpJungleBase):
    def test_red_concedes_and_blue_wins(self):
        data = self.initial_pvp()
        board_before = copy.deepcopy(data["board"])
        moves_before = copy.deepcopy(data["moves"])
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["winning_reason"], "concede")
        self.assertEqual(data["next"], HUMAN)
        self.assertEqual(data["board"], board_before)
        self.assertEqual(data["moves"], moves_before)
        self.assertEqual(data["pvp"], True)
        self.assertEqual(data["seat_names"], list(NAMES))
        self.assertIn("红方甲", turn.facts)
        self.assertIn("蓝方乙", turn.facts)
        self.assertIn("认输", turn.facts)
        self.assertIn("拿下", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["winning_reason"], "concede")
        self.assertEqual(view["legal_moves"], [])
        # 终局后任何一方再点认输都不覆盖结果。
        before = copy.deepcopy(data)
        again = self.game.concede(data)
        self.assertTrue(again.finished)
        self.assertEqual(again.outcome, "bot_won")
        self.assertEqual(data, before)

    def test_blue_concedes_on_their_turn_and_red_wins(self):
        data = self.initial_pvp()
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        self.assertEqual(data["next"], AI)
        board_before = copy.deepcopy(data["board"])
        moves_before = copy.deepcopy(data["moves"])
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["winning_reason"], "concede")
        self.assertEqual(data["next"], AI)
        self.assertEqual(data["board"], board_before)
        self.assertEqual(data["moves"], moves_before)
        self.assertIn("蓝方乙", turn.facts)
        self.assertIn("红方甲", turn.facts)
        self.assertIn("认输", turn.facts)
        self.assertIn("拿下", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)
        self.assertEqual(self.game.public(data)["legal_moves"], [])

    def test_pvp_concede_keeps_already_finished_outcome(self):
        data = self.state_of(
            (HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6),
            (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6), next_turn=HUMAN,
        )
        self.game.advance(data, self.payload((1, 3), (0, 3)), self.rng)
        self.assertEqual(data["status"], "user_won")
        before = copy.deepcopy(data)
        for _ in range(2):
            turn = self.game.concede(data)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "user_won")
            self.assertEqual(data, before)
            self.assertEqual(data["winning_reason"], "den")
        lost = self.state_of(
            (AI, "lion", 7, 3), (HUMAN, "elephant", 6, 0),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.game.advance(lost, self.payload((7, 3), (8, 3)), self.rng)
        before = copy.deepcopy(lost)
        turn = self.game.concede(lost)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(lost, before)
        self.assertEqual(lost["winning_reason"], "den")

    def test_concede_on_pvp_shows_neutral_result_to_scene_details(self):
        data = self.initial_pvp()
        self.game.concede(data)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["status"], "bot_won")
        self.assertEqual(details["winning_reason"], "concede")
        self.assertIn("蓝方乙（蓝方）获胜", details["summary"])
        self.assertIn("主动结束本局", details["summary"])
        self.assert_neutral_pvp_text(details["summary"])
        self.assertNotIn("用户", details["summary"])

    def test_ai_delay_is_none_in_pvp_and_unchanged_in_solo(self):
        data = self.initial_pvp()
        self.assertIsNone(self.game.ai_delay(data))
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        self.assertEqual(data["next"], AI)
        self.assertIsNone(self.game.ai_delay(data))
        # 即使构造为终局/蓝方回合，pvp 也永远不安排 AI。
        finished = self.state_of((AI, "elephant", 2, 1), (HUMAN, "cat", 8, 6),
                                 next_turn=AI, status="stopped")
        self.assertIsNone(self.game.ai_delay(finished))
        # solo 回归：蓝方回合仍返回延迟。
        solo = self.game.start({}, random.Random(1))
        self.game.advance(solo, self.payload((6, 0), (5, 0)), self.rng)
        self.assertIsNotNone(self.game.ai_delay(solo))
        self.assertAlmostEqual(self.game.ai_delay(solo), self.game.AI_DELAY)

    async def test_ai_turn_is_harmless_in_pvp_on_blue_turn(self):
        data = self.initial_pvp()
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        self.assertEqual(data["next"], AI)
        before = copy.deepcopy(data)
        turn = await self.game.ai_turn(data, NoRandom(), no_model)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertTrue(turn.facts)
        self.assertIn("双人", turn.facts)
        self.assertIn("不会代走", turn.facts)
        self.assertEqual(data, before)
        self.assertEqual(data["moves"], before["moves"])

    async def test_ai_turn_is_harmless_in_pvp_on_red_turn_and_after_finish(self):
        data = self.initial_pvp()
        before = copy.deepcopy(data)
        turn = await self.game.ai_turn(data, NoRandom(), no_model)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        finished = self.state_of(
            (HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6),
            (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6), next_turn=HUMAN,
        )
        self.game.advance(finished, self.payload((1, 3), (0, 3)), self.rng)
        before = copy.deepcopy(finished)
        turn = await self.game.ai_turn(finished, NoRandom(), no_model)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.facts)
        self.assertEqual(finished, before)

    def test_red_hint_is_legal_readonly_and_playable(self):
        data = self.initial_pvp()
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("建议", turn.facts)
        self.assertIn("红方甲", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assert_move_from_hint(data, turn.facts, HUMAN)
        self.assertEqual(data, before)

    def test_blue_hint_is_legal_readonly_and_playable(self):
        data = self.initial_pvp()
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        self.assertEqual(data["next"], AI)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("建议", turn.facts)
        self.assertIn("蓝方乙", turn.facts)
        self.assertIn("蓝方", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)
        self.assert_move_from_hint(data, turn.facts, AI)
        self.assertEqual(data, before)

    def test_hint_when_side_to_move_has_no_moves_is_readonly(self):
        for side, next_turn, spec in (
            (HUMAN, HUMAN, ((HUMAN, "elephant", 6, 1), (AI, "rat", 6, 0),
                            (AI, "rat", 6, 2), (AI, "rat", 7, 1))),
            (AI, AI, ((AI, "elephant", 2, 1), (HUMAN, "rat", 1, 1),
                      (HUMAN, "rat", 2, 0), (HUMAN, "rat", 2, 2))),
        ):
            with self.subTest(side=side):
                data = self.state_of(*spec, next_turn=next_turn)
                self.assertEqual(self.legal(data, side), [])
                before = copy.deepcopy(data)
                turn = self.game.hint(data)
                self.assertEqual(data, before)
                self.assertFalse(turn.finished)
                self.assertIn("没有合法", turn.facts)
                self.assert_neutral_pvp_text(turn.facts)

    def test_hint_after_pvp_finish_is_readonly_reminder(self):
        data = self.state_of(
            (HUMAN, "lion", 1, 3), (AI, "elephant", 2, 6),
            (HUMAN, "cat", 8, 6), (AI, "cat", 0, 6), next_turn=HUMAN,
        )
        self.game.advance(data, self.payload((1, 3), (0, 3)), self.rng)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("结束", turn.facts)


# ===========================================================================
# 文案 / 公开视图 / 场景摘要
# ===========================================================================
class PvpProjectionTests(PvpJungleBase):
    def test_opening_mentions_both_seats_and_is_neutral(self):
        data = self.initial_pvp()
        before = copy.deepcopy(data)
        turn = self.game.opening(data)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        for token in ("双人斗兽棋", "红方甲", "蓝方乙", "红方", "蓝方", "先手", "后手",
                      "鼠", "陷阱", "兽穴", "跳", "轮流"):
            self.assertIn(token, turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)
        self.assertNotIn("0.45", turn.facts)
        self.assertNotIn("自动应手（", turn.facts)

    def test_opening_without_injected_names_uses_neutral_fallbacks(self):
        data = self.game.start({}, random.Random(1))
        data["pvp"] = True
        turn = self.game.opening(data)
        self.assertIn("红方玩家", turn.facts)
        self.assertIn("蓝方玩家", turn.facts)
        self.assert_neutral_pvp_text(turn.facts)
        self.assertNotIn("你", turn.facts)

    def test_pvp_instructions_are_neutral_and_keep_rule_version(self):
        data = self.initial_pvp()
        text = self.game.instructions(data)
        for token in ("jc-1.0", "双人对战", "红方甲", "蓝方乙", "7 列 × 9 行",
                      "鼠可以吃象", "象不能吃鼠", "同级不能互吃", "只有鼠能进入河流",
                      "跳过整条河", "陷阱", "等级视为 0", "进入对方兽穴立即获胜",
                      "吃光对方棋子获胜", "没有任何合法走法", "不设和棋"):
            self.assertIn(token, text)
        self.assert_neutral_pvp_text(text)
        self.assertNotIn("你", text)
        self.assertNotIn("0.45", text)
        self.assertEqual(self.game.public(data)["rules"], text)

    def test_pvp_public_view_adds_only_pvp_and_seat_names(self):
        data = self.initial_pvp()
        view = self.game.public(data)
        self.assertEqual(set(view), PVP_PUBLIC_KEYS)
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], list(NAMES))
        self.assertEqual(view["next"], HUMAN)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["coordinates"],
                         "列 A–G 从左到右，行 1–9 从上到下；红方（席 0）在下方，蓝方（席 1）在上方。")
        self.assertNotIn("伙伴", view["coordinates"])
        self.assertNotIn("你", view["coordinates"])
        self.assertEqual(view["legal_moves"] and len(view["legal_moves"]), 24)
        expected = self.legal(data, HUMAN)
        actual = [(tuple(item["from"]), tuple(item["to"])) for item in view["legal_moves"]]
        self.assertEqual(actual, [((fr, fc), (tr, tc)) for fr, fc, tr, tc in expected])

    def test_pvp_public_legal_moves_follow_the_side_to_move(self):
        data = self.initial_pvp()
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        self.assertEqual(data["next"], AI)
        view = self.game.public(data)
        expected = self.legal(data, AI)
        self.assertGreater(len(expected), 0)
        actual = [(tuple(item["from"]), tuple(item["to"])) for item in view["legal_moves"]]
        self.assertEqual(actual, [((fr, fc), (tr, tc)) for fr, fc, tr, tc in expected])
        # 蓝方回合广告的是蓝方走法，不含红方的起点。
        self.assertTrue(all(data["board"][item["from"][0]][item["from"][1]]["side"] == AI
                            for item in view["legal_moves"]))
        self.game.advance(data, self.payload((0, 0), (1, 0)), self.rng)
        self.assertEqual(data["next"], HUMAN)
        view = self.game.public(data)
        expected = self.legal(data, HUMAN)
        actual = [(tuple(item["from"]), tuple(item["to"])) for item in view["legal_moves"]]
        self.assertEqual(actual, [((fr, fc), (tr, tc)) for fr, fc, tr, tc in expected])
        self.assertTrue(all(data["board"][item["from"][0]][item["from"][1]]["side"] == HUMAN
                            for item in view["legal_moves"]))

    def test_pvp_public_legal_moves_include_jump_and_capture_flags_for_blue(self):
        data = self.state_of(
            (AI, "lion", 4, 0), (HUMAN, "wolf", 4, 3),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        view = self.game.public(data)
        by_pair = {(tuple(item["from"]), tuple(item["to"])): item for item in view["legal_moves"]}
        jump_capture = by_pair[((4, 0), (4, 3))]
        self.assertTrue(jump_capture["jump"])
        self.assertTrue(jump_capture["capture"])
        self.assertEqual(set(jump_capture), {"from", "to", "jump", "capture"})
        quiet = by_pair[((4, 0), (3, 0))]
        self.assertFalse(quiet["jump"])
        self.assertFalse(quiet["capture"])

    def test_pvp_public_finished_view_has_no_legal_moves_and_keeps_seats(self):
        data = self.state_of(
            (AI, "lion", 7, 3), (HUMAN, "elephant", 6, 0),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.game.advance(data, self.payload((7, 3), (8, 3)), self.rng)
        view = self.game.public(data)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["winning_reason"], "den")
        self.assertEqual(view["legal_moves"], [])
        self.assertIs(view["pvp"], True)
        self.assertEqual(view["seat_names"], list(NAMES))

    def test_pvp_public_view_is_deep_copied(self):
        data = self.initial_pvp()
        view = self.game.public(data)
        snapshot_view = copy.deepcopy(view)
        private_snapshot = copy.deepcopy(data)
        view["board"][0][0]["kind"] = "rat"
        view["seat_names"][0] = "篡改"
        view["seat_names"].append("多余")
        view["pvp"] = False
        view["legal_moves"][0]["from"][0] = 99
        view["piece_counts"]["human"] = 0
        self.assertEqual(data, private_snapshot)
        self.assertEqual(self.game.public(data), snapshot_view)
        # 反过来改内部状态也不影响旧投影。
        data["seat_names"][0] = "改内部"
        self.assertEqual(view["seat_names"][0], "篡改")

    def test_pvp_public_without_seat_names_uses_neutral_fallbacks(self):
        data = self.game.start({}, random.Random(1))
        data["pvp"] = True
        view = self.game.public(data)
        self.assertEqual(set(view), PVP_PUBLIC_KEYS)
        self.assertEqual(view["seat_names"], ["红方玩家", "蓝方玩家"])
        self.assertIs(view["pvp"], True)

    def test_pvp_public_omits_pvp_keys_when_flag_is_false_or_absent(self):
        solo = self.game.start({}, random.Random(1))
        self.assertEqual(set(self.game.public(solo)), PUBLIC_KEYS)
        self.assertNotIn("pvp", self.game.public(solo))
        solo["pvp"] = False
        self.assertEqual(set(self.game.public(solo)), PUBLIC_KEYS)
        self.assertEqual(self.game.opening(solo).facts,
                         self.game.opening(self.game.start({}, random.Random(1))).facts)
        self.assertEqual(self.game.instructions(solo),
                         self.game.instructions(self.game.start({}, random.Random(1))))

    def test_scene_details_pvp_is_neutral_and_switches_turn_text(self):
        data = self.initial_pvp()
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        view = self.game.public(data)
        snapshot = copy.deepcopy(view)
        details = self.game.scene_details(view)
        self.assertEqual(view, snapshot)
        self.assertIn("斗兽棋（双人）", details["summary"])
        self.assertIn("共 1 手", details["summary"])
        self.assertIn("轮到蓝方乙（蓝方）走棋", details["summary"])
        self.assertIn("红方 8 枚", details["summary"])
        self.assertIn("蓝方 8 枚", details["summary"])
        self.assertIs(details["pvp"], True)
        self.assertEqual(details["seat_names"], list(NAMES))
        self.assertEqual(details["status"], "playing")
        self.assertEqual(details["next"], AI)
        self.assert_neutral_pvp_text(details["summary"])
        self.assertNotIn("用户", details["summary"])
        self.assertNotIn("AI伙伴", details["summary"])
        self.game.advance(data, self.payload((0, 0), (1, 0)), self.rng)
        details = self.game.scene_details(self.game.public(data))
        self.assertIn("轮到红方甲（红方）走棋", details["summary"])
        self.assertEqual(details["next"], HUMAN)

    def test_scene_details_pvp_after_den_win_and_no_moves(self):
        won = self.state_of(
            (AI, "lion", 7, 3), (HUMAN, "elephant", 6, 0),
            (AI, "cat", 0, 6), (HUMAN, "cat", 8, 6), next_turn=AI,
        )
        self.game.advance(won, self.payload((7, 3), (8, 3)), self.rng)
        details = self.game.scene_details(self.game.public(won))
        self.assertEqual(details["status"], "bot_won")
        self.assertIn("蓝方乙（蓝方）获胜", details["summary"])
        self.assertIn("踏入对方兽穴", details["summary"])
        self.assert_neutral_pvp_text(details["summary"])
        self.assertNotIn("AI伙伴", details["summary"])
        self.assertEqual(details["last_move"]["actor"], AI)
        self.assertIn("狮从", details["last_move"]["text"])

        no_moves = self.state_of(
            (HUMAN, "elephant", 6, 1),
            (AI, "rat", 6, 0), (AI, "rat", 6, 2), (AI, "rat", 7, 1),
            (AI, "cat", 0, 6), next_turn=HUMAN,
        )
        self.game.advance(no_moves, "not even json", self.rng)
        details = self.game.scene_details(self.game.public(no_moves))
        self.assertEqual(details["status"], "bot_won")
        self.assertIn("蓝方乙（蓝方）获胜", details["summary"])
        self.assertIn("对方无合法走法", details["summary"])
        self.assert_neutral_pvp_text(details["summary"])

    def test_scene_details_pvp_handles_view_without_seat_names(self):
        view = {"pvp": True, "status": "playing", "next": HUMAN, "move_count": 0}
        details = self.game.scene_details(view)
        self.assertIsInstance(details, dict)
        self.assertEqual(details["seat_names"], ["红方玩家", "蓝方玩家"])
        self.assertIn("红方玩家（红方）", details["summary"])
        self.assert_neutral_pvp_text(details["summary"])

    def test_describe_action_is_neutral_for_blue_and_red(self):
        data = self.initial_pvp()
        self.assertEqual(self.game.describe_action(data, self.payload((6, 0), (5, 0))),
                         "红方象从 A7 到 A6。")
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        before = copy.deepcopy(data)
        text = self.game.describe_action(data, self.payload((0, 0), (1, 0)))
        self.assertEqual(text, "蓝方狮从 A1 到 A2。")
        self.assertEqual(data, before)
        self.assert_neutral_pvp_text(text)
        self.assertNotIn("你", text)
        # 空起点的兜底描述在蓝方回合也应指向蓝方，而不是固定红方。
        self.assertEqual(self.game.describe_action(data, self.payload((4, 4), (4, 5))),
                         "蓝方想把棋子从 E5 走到 F5。")
        # solo 文案保持“红方”兜底。
        solo = self.game.start({}, random.Random(1))
        self.assertEqual(self.game.describe_action(solo, self.payload((4, 4), (4, 5))),
                         "红方想把棋子从 E5 走到 F5。")


# ===========================================================================
# solo 回归 / start / restart / 重开
# ===========================================================================
class PvpSoloRegressionTests(PvpJungleBase):
    def test_pvp_false_or_absent_keeps_solo_turn_gate(self):
        solo = self.game.start({}, random.Random(1))
        self.assertNotIn("pvp", solo)
        self.assertFalse(self.game._pvp(solo))
        turn = self.game.advance(solo, self.payload((6, 0), (5, 0)), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(solo["next"], AI)
        self.assertIn("轮到我了", turn.facts)
        before = copy.deepcopy(solo)
        blocked = self.game.advance(solo, self.payload((0, 0), (1, 0)), self.rng)
        self.assertFalse(blocked.finished)
        self.assertIn("等我把这一手走完", blocked.facts)
        self.assertEqual(solo, before)
        self.assertNotIn("pvp", self.game.public(solo))
        self.assertIsNotNone(self.game.ai_delay(solo))
        self.assertEqual(self.game.concede(solo).outcome, "stopped")

    def test_pvp_false_state_rejects_second_side_even_if_flag_is_explicit(self):
        data = self.game.start({}, random.Random(1))
        data["pvp"] = False
        data["seat_names"] = list(NAMES)
        self.game.advance(data, self.payload((6, 0), (5, 0)), self.rng)
        self.assertEqual(data["next"], AI)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, self.payload((0, 0), (1, 0)), self.rng)
        self.assertFalse(turn.finished)
        self.assertIn("等我把这一手走完", turn.facts)
        self.assertEqual(data, before)
        self.assertEqual(set(self.game.public(data)), PUBLIC_KEYS)
        self.assertEqual(self.game.concede(data).outcome, "stopped")

    def test_start_and_restart_seed_pvp_meta_only_when_explicit(self):
        # 纯 solo 的 start/restart 永远不带 PvP 元数据。
        fresh = self.game.start({}, random.Random(1))
        self.assertNotIn("pvp", fresh)
        self.assertNotIn("seat_names", fresh)
        self.assertEqual(fresh["next"], HUMAN)
        pvp_view = self.game.public(self.initial_pvp())
        self.assertIs(pvp_view["pvp"], True)
        # 旧 PvP 房间的 public view 里带 pvp；plain solo restart 也不得继承。
        solo_after_pvp = self.game.restart({}, random.Random(1), pvp_view)
        self.assertEqual(solo_after_pvp, fresh)
        self.assertNotIn("pvp", solo_after_pvp)
        # 显式 pvp config 可以播种标记，start / restart 都生效。
        started = self.game.start({"pvp": True, "seat_names": list(NAMES)}, random.Random(2))
        self.assertIs(started["pvp"], True)
        self.assertEqual(started["seat_names"], list(NAMES))
        self.assertEqual(started["next"], HUMAN)
        self.assertEqual(started["moves"], [])
        replayed = self.game.restart({"pvp": True, "seat_names": list(NAMES)}, random.Random(3), None)
        self.assertIs(replayed["pvp"], True)
        self.assertEqual(replayed["seat_names"], list(NAMES))
        self.assertEqual(replayed["moves"], [])
        # 只带 pvp=True 的 restart 可从旧 PvP public view 恢复席名。
        recovered = self.game.restart({"pvp": True}, random.Random(4), pvp_view)
        self.assertIs(recovered["pvp"], True)
        self.assertEqual(recovered["seat_names"], list(NAMES))
        self.assertEqual(recovered["moves"], [])
        # core 的标准路径：plain start/restart 后注入标记，再让席 1 先走不行、席 0 可走。
        restarted = self.game.restart({}, random.Random(1), None)
        self.assertNotIn("pvp", restarted)
        restarted["pvp"] = True
        restarted["seat_names"] = list(NAMES)
        self.assertFalse(self.game.advance(restarted, self.payload((0, 0), (1, 0)), self.rng).finished)
        self.assertEqual(restarted["next"], HUMAN)
        self.assertEqual(restarted["moves"], [])
        turn = self.game.advance(restarted, self.payload((6, 0), (5, 0)), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(restarted["next"], AI)
        self.assertEqual(restarted["pvp"], True)
        self.assertEqual(restarted["seat_names"], list(NAMES))

    def test_solo_hint_and_ai_delay_are_unchanged(self):
        solo = self.game.start({}, random.Random(1))
        turn = self.game.hint(solo)
        self.assertIn("可以试试", turn.facts)
        self.assertNotIn("轮到红方甲", turn.facts)
        self.assertIn("建议", turn.facts)
        self.game.advance(solo, self.payload((6, 0), (5, 0)), self.rng)
        self.assertIsNotNone(self.game.ai_delay(solo))
        waiting = self.game.hint(solo)
        self.assertIn("等我把这一手走完", waiting.facts)

    def test_solo_concede_is_still_stopped(self):
        solo = self.game.start({}, random.Random(1))
        turn = self.game.concede(solo)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(solo["status"], "stopped")
        self.assertEqual(solo["winning_reason"], "concede")


if __name__ == "__main__":
    unittest.main()
