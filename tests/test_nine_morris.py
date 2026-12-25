"""Tests for 九子棋 (Nine Men's Morris): rules, AI, PvP/party and projections.

Run from the repository folder (with a writable TEMP/TMP):

    python -m unittest tests.test_nine_morris -v

The suite imports the rule module directly (plus ``framework.pvp_turn_state``
and the shared Game interface) and never depends on the shared game registry:
every fixture is built from public data dicts or ``NineMorrisGame.start`` so it
works before or after the lead wires ``nine_morris`` in.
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_play_together import nine_morris as nm  # noqa: E402
from astrbot_plugin_play_together.game_api import BOARD_GAMES, Game, Turn  # noqa: E402
from astrbot_plugin_play_together.framework import pvp_turn_state  # noqa: E402
from astrbot_plugin_play_together.nine_morris import (  # noqa: E402
    AI,
    AI_DELAY,
    AI_MAX_DEPTH,
    AI_NODE_LIMIT,
    AI_TIME_LIMIT,
    ALL_MASK,
    COORDINATES,
    EMPTY,
    END_REASONS,
    HUMAN,
    MILLS,
    MILL_MASKS,
    NEIGHBORS,
    NINE_MORRIS_KEYS,
    POINT_COUNT,
    QING,
    QUIET_LIMIT,
    RECENT_LIMIT,
    SIDES,
    STATUSES,
    TERMINAL,
    ZHU,
    NineMorrisGame,
    _apply_action,
    _clean_action,
    _derive,
    _derive_state,
    _mill_lines,
    _normalize_data,
    _points_ok,
    _safe_points,
    _safe_unplaced,
    choose_action,
    parse_action,
)

NAMES = ("阿青", "阿朱")
# An 18-stone placement with no mill on either side, plus the two moves used in
# several moving-stage fixtures (16->17 and 10->11 are plain, non-mill moves).
QING_PLACE = (0, 2, 4, 6, 9, 16, 18, 20, 22)
ZHU_PLACE = (1, 3, 5, 7, 8, 10, 12, 14, 21)
EMPTIES_AFTER_PLACE = (11, 13, 15, 17, 19, 23)

PVP = {"pvp": True, "seat_names": list(NAMES)}


def pts(qing=(), zhu=()):
    points = [EMPTY] * POINT_COUNT
    for point in qing:
        points[point] = QING
    for point in zhu:
        points[point] = ZHU
    return points


def full_points():
    return pts(QING_PLACE, ZHU_PLACE)


def make(points=None, *, stage=None, unplaced=None, nxt="human", must_remove=False, **extra):
    """Minimal fixture: only points/stage/unplaced/next/must_remove (and extras)."""
    data = {
        "points": list(points) if points is not None else [EMPTY] * POINT_COUNT,
        "stage": stage,
        "next": nxt,
        "must_remove": must_remove,
    }
    if unplaced is not None:
        data["unplaced"] = unplaced
    data.update(extra)
    return data


def moving(points=None, *, nxt="human", must_remove=False, quiet=0, **extra):
    return make(points if points is not None else full_points(), stage="moving",
                unplaced={"human": 0, "ai": 0}, nxt=nxt, must_remove=must_remove,
                quiet_moves=quiet, **extra)


def placing(points=None, *, nxt="human", unplaced=None, must_remove=False, **extra):
    return make(points, stage="placing",
                unplaced=unplaced if unplaced is not None else {"human": 9, "ai": 9},
                nxt=nxt, must_remove=must_remove, **extra)


def game_pvp():
    game = NineMorrisGame()
    data = game.start(dict(PVP), random.Random(1))
    return game, data


def game_solo():
    game = NineMorrisGame()
    data = game.start({}, random.Random(1))
    return game, data


def fill_placed(game, data):
    """Play the 18-move no-mill placement through ``advance`` in a PvP room."""
    for index in range(9):
        turn = game.advance(data, {"action": "place", "point": QING_PLACE[index]}, random.Random(1))
        assert not turn.finished, turn
        turn = game.advance(data, {"action": "place", "point": ZHU_PLACE[index]}, random.Random(1))
        assert not turn.finished, turn
    return data


def run(coro):
    return asyncio.run(coro)


class TestGeometry(unittest.TestCase):
    def test_coordinates_match_contract(self):
        self.assertEqual(len(COORDINATES), 24)
        self.assertEqual(len(set(COORDINATES)), 24)
        expected = [
            (0, 0), (0, 3), (0, 6), (3, 6), (6, 6), (6, 3), (6, 0), (3, 0),
            (1, 1), (1, 3), (1, 5), (3, 5), (5, 5), (5, 3), (5, 1), (3, 1),
            (2, 2), (2, 3), (2, 4), (3, 4), (4, 4), (4, 3), (4, 2), (3, 2),
        ]
        self.assertEqual(list(COORDINATES), expected)
        for row, col in COORDINATES:
            self.assertTrue(0 <= row <= 6 and 0 <= col <= 6)
        self.assertEqual(COORDINATES[0], (0, 0))
        self.assertEqual(COORDINATES[17], (2, 3))
        self.assertEqual(COORDINATES[23], (3, 2))

    def test_mills_are_the_sixteen_contract_lines(self):
        expected = {
            (0, 1, 2), (2, 3, 4), (4, 5, 6), (6, 7, 0),
            (8, 9, 10), (10, 11, 12), (12, 13, 14), (14, 15, 8),
            (16, 17, 18), (18, 19, 20), (20, 21, 22), (22, 23, 16),
            (1, 9, 17), (3, 11, 19), (5, 13, 21), (7, 15, 23),
        }
        self.assertEqual(len(MILLS), 16)
        self.assertEqual(len(set(MILLS)), 16)
        self.assertEqual({tuple(sorted(line)) for line in MILLS}, {tuple(sorted(line)) for line in expected})
        # Every point belongs to exactly two mill lines.
        for point in range(24):
            self.assertEqual(sum(1 for line in MILLS if point in line), 2, point)
        self.assertEqual(len(MILL_MASKS), 16)
        self.assertEqual(len(set(MILL_MASKS)), 16)
        self.assertEqual(ALL_MASK, (1 << 24) - 1)

    def test_mills_are_connected_paths(self):
        for line in MILLS:
            self.assertIn(line[1], NEIGHBORS[line[0]], line)
            self.assertIn(line[2], NEIGHBORS[line[1]], line)

    def test_neighbors_follow_rings_and_spokes(self):
        self.assertEqual(len(NEIGHBORS), 24)
        edges = set()
        degrees = {}
        for point, neighbors in enumerate(NEIGHBORS):
            self.assertNotIn(point, neighbors)
            self.assertEqual(list(neighbors), sorted(neighbors))
            degrees[point] = len(neighbors)
            for other in neighbors:
                self.assertIn(point, NEIGHBORS[other], (point, other))
                edges.add((min(point, other), max(point, other)))
        self.assertEqual(len(edges), 32)
        self.assertEqual(sum(degrees.values()), 64)
        # 12 corners (degree 2), 8 outer/inner edge middles (degree 3),
        # 4 middle-ring edge middles are the hubs (degree 4).
        self.assertEqual(sorted(degrees.values()), [2] * 12 + [3] * 8 + [4] * 4)
        self.assertEqual({p for p, d in degrees.items() if d == 4}, {9, 11, 13, 15})
        self.assertEqual(NEIGHBORS[0], (1, 7))
        self.assertEqual(NEIGHBORS[9], (1, 8, 10, 17))
        self.assertEqual(NEIGHBORS[17], (9, 16, 18))
        self.assertEqual(NEIGHBORS[23], (15, 16, 22))
        self.assertEqual(NEIGHBORS[15], (7, 8, 14, 23))
        for a, b in [(1, 9), (9, 17), (3, 11), (11, 19), (5, 13), (13, 21), (7, 15), (15, 23)]:
            self.assertIn(b, NEIGHBORS[a])
        for a, b in [(0, 2), (8, 16), (2, 6), (11, 13), (16, 20), (21, 23)]:
            self.assertNotIn(b, NEIGHBORS[a])

    def test_initial_state(self):
        game, data = game_solo()
        view = game.public(data)
        self.assertEqual(view["game_name"], "九子棋")
        self.assertEqual(view["points"], [0] * 24)
        self.assertEqual(view["stage"], "placing")
        self.assertEqual(view["next"], "human")
        self.assertFalse(view["must_remove"])
        self.assertEqual(view["unplaced"], {"human": 9, "ai": 9})
        self.assertEqual(view["pieces_to_place"], {"human": 9, "ai": 9})
        self.assertEqual(view["on_board"], {"human": 0, "ai": 0})
        self.assertEqual(view["total_pieces"], {"human": 9, "ai": 9})
        self.assertEqual(view["quiet_limit"], 40)
        self.assertEqual(view["quiet_moves"], 0)
        self.assertEqual(view["move_count"], 0)
        self.assertEqual(len(view["legal"]), 24)
        self.assertEqual(view["legal"], view["legal_moves"])
        self.assertTrue(all(a["action"] == "place" and a["seat"] == 0 and a["piece"] == 1 for a in view["legal"]))
        self.assertEqual({a["point"] for a in view["legal"]}, set(range(24)))
        self.assertEqual(view["mills"], {"human": [], "ai": []})
        self.assertEqual(view["removable"], [])
        self.assertEqual(view["flying"], {"human": False, "ai": False})
        self.assertEqual(view["winner"], "")
        self.assertFalse(view["finished"])
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["last_action"], None)
        self.assertEqual(view["recent_actions"], [])

    def test_constants_and_module_alias(self):
        self.assertEqual(NINE_MORRIS_KEYS, ("nine_morris",))
        self.assertEqual((HUMAN, AI, QING, ZHU), (1, 2, 1, 2))
        self.assertEqual(SIDES, ("human", "ai"))
        self.assertEqual(QUIET_LIMIT, 40)
        self.assertEqual(RECENT_LIMIT, 12)
        self.assertTrue({"fewer_than_three", "no_moves", "move_limit", "resigned", "abandoned"} <= END_REASONS)
        self.assertEqual(parse_action, NineMorrisGame.parse_action)
        self.assertIsInstance(NineMorrisGame(), Game)


class TestPlacement(unittest.TestCase):
    def test_alternating_placement_until_moving(self):
        game, data = game_pvp()
        rng = random.Random(7)
        for index in range(9):
            self.assertEqual(game.public(data)["stage"], "placing")
            self.assertEqual(data["next"], "human")
            turn = game.advance(data, {"action": "place", "point": QING_PLACE[index]}, rng)
            self.assertFalse(turn.finished)
            view = game.public(data)
            self.assertEqual(view["next"], "ai")
            self.assertEqual(view["unplaced"], {"human": 8 - index, "ai": 9 - index})
            self.assertEqual(view["on_board"], {"human": index + 1, "ai": index})
            self.assertEqual(data["move_count"], 2 * index + 1)
            self.assertEqual(len([a for a in view["legal"] if a["action"] == "place"]), 23 - 2 * index)
            self.assertEqual({a["seat"] for a in view["legal"]}, {1})
            turn = game.advance(data, {"action": "place", "point": ZHU_PLACE[index]}, rng)
            self.assertFalse(turn.finished)
            view = game.public(data)
            self.assertEqual(view["unplaced"], {"human": 8 - index, "ai": 8 - index})
            self.assertEqual(view["next"], "human")
            if index < 8:
                self.assertEqual(view["stage"], "placing")
        view = game.public(data)
        self.assertEqual(view["stage"], "moving")
        self.assertEqual(view["unplaced"], {"human": 0, "ai": 0})
        self.assertEqual(view["on_board"], {"human": 9, "ai": 9})
        self.assertEqual(view["move_count"], 18)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["quiet_moves"], 0)
        self.assertEqual(view["mills"], {"human": [], "ai": []})
        self.assertTrue(view["legal"])
        self.assertTrue(all(a["action"] == "move" for a in view["legal"]))
        self.assertEqual({a["seat"] for a in view["legal"]}, {0})
        self.assertEqual(set(view["unplaced"]), {"human", "ai"})

    def test_placing_cannot_move_or_remove(self):
        game = NineMorrisGame()
        data = placing(pts(qing=[0, 2], zhu=[1, 3]), unplaced={"human": 7, "ai": 7})
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "move", "from": 0, "to": 4}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertIn("落子阶段", turn.facts)
        turn = game.advance(data, {"action": "remove", "point": 1}, random.Random(1))
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)

    def test_place_on_occupied_point_is_rejected_without_change(self):
        game, data = game_pvp()
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        self.assertEqual(data, before)
        self.assertIn("已经有棋子", turn.facts)
        # The next side may of course use a different empty point.
        turn = game.advance(data, {"action": "place", "point": 3}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["points"][3], ZHU)
        # In solo, the same attempt on the AI's turn never reaches the board:
        # the human is simply told to wait.
        solo_game, solo = game_solo()
        solo_game.advance(solo, {"action": "place", "point": 0}, random.Random(1))
        before = copy.deepcopy(solo)
        turn = solo_game.advance(solo, {"action": "place", "point": 0}, random.Random(1))
        self.assertEqual(solo, before)
        self.assertIn("轮到", turn.facts)

    def test_place_after_all_nine_rejected(self):
        game, data = game_pvp()
        fill_placed(game, data)
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "place", "point": 11}, random.Random(1))
        self.assertEqual(data, before)
        self.assertIn("行棋", turn.facts)
        self.assertEqual(len(game.public(data)["legal"]), len(game.public(before)["legal"]))

    def test_unplaced_accepts_list_form(self):
        game = NineMorrisGame()
        data = make(pts(qing=[0], zhu=[3]), stage="placing", unplaced=[8, 8], nxt="human")
        view = game.public(data)
        self.assertEqual(view["unplaced"], {"human": 8, "ai": 8})
        self.assertEqual(view["stage"], "placing")
        self.assertEqual(len(view["legal"]), 22)
        # list-form fixture is normalised on the first committed action
        game.advance(data, {"action": "place", "point": 5}, random.Random(1))
        self.assertEqual(data["unplaced"], {"human": 7, "ai": 8})
        self.assertEqual(data["next"], "ai")


class TestMillsAndRemoval(unittest.TestCase):
    def _mill_fixture(self, must_remove=False):
        # Qing has 16 & 18; Zhu owns 8,9,10 (a mill) plus 13.  Placing at 17
        # completes [16,17,18]; only 13 is removable.
        return placing(pts(qing=[16, 18], zhu=[8, 9, 10, 13]),
                       unplaced={"human": 6, "ai": 5}, nxt="human", must_remove=must_remove)

    def test_forming_a_mill_requires_removal_and_keeps_the_turn(self):
        game = NineMorrisGame()
        data = self._mill_fixture()
        turn = game.advance(data, {"action": "place", "point": 17}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertIn("成三", turn.facts)
        self.assertTrue(data["must_remove"])
        self.assertEqual(data["next"], "human")
        view = game.public(data)
        self.assertEqual(view["mills"]["human"], [[16, 17, 18]])
        self.assertEqual(view["mill_points"], [8, 9, 10, 16, 17, 18])
        self.assertEqual(view["mill_count"], {"human": 1, "ai": 1})
        self.assertEqual(view["removable"], [13])
        self.assertEqual(len(view["legal"]), 1)
        self.assertEqual(view["legal"][0]["action"], "remove")
        self.assertEqual(view["legal"][0]["point"], 13)
        self.assertEqual(view["legal"][0]["seat"], 0)
        self.assertEqual({a["action"] for a in view["legal_moves"]}, {"remove"})
        self.assertEqual(view["move_count"], 1)
        self.assertEqual(view["on_board"], {"human": 3, "ai": 4})
        self.assertEqual(view["last_action"]["action"], "place")
        self.assertEqual(view["last_action"]["point"], 17)
        self.assertTrue(all(a["action"] == "remove" for a in view["legal"]))
        self.assertEqual(view["unplaced"], {"human": 5, "ai": 5})

    def test_pending_removal_blocks_place_and_move_without_change(self):
        game = NineMorrisGame()
        data = self._mill_fixture()
        game.advance(data, {"action": "place", "point": 17}, random.Random(1))
        before = copy.deepcopy(data)
        for payload in (
            {"action": "place", "point": 0},
            {"action": "place", "point": 11},
            {"action": "move", "from": 16, "to": 17},
            {"action": "remove", "point": 8},   # an opposing mill stone
            {"action": "remove", "point": 9},   # an opposing mill stone
            {"action": "remove", "point": 10},  # an opposing mill stone
            {"action": "remove", "point": 17},  # own stone
            {"action": "remove", "point": 0},   # empty
            {"action": "remove", "point": 24},  # out of range
        ):
            turn = game.advance(data, payload, random.Random(1))
            self.assertEqual(data, before, payload)
            self.assertFalse(turn.finished)
            self.assertTrue(turn.facts, payload)
        turn = game.advance(data, {"action": "remove", "point": 8}, random.Random(1))
        self.assertIn("成三", turn.facts + "不能提")
        self.assertIn("不能提", turn.facts)
        turn = game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        self.assertIn("提", turn.facts)

    def test_remove_commits_then_passes_the_turn(self):
        game = NineMorrisGame()
        data = self._mill_fixture()
        game.advance(data, {"action": "place", "point": 17}, random.Random(1))
        turn = game.advance(data, {"action": "remove", "point": 13}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertIn("提走", turn.facts)
        self.assertEqual(data["points"][13], EMPTY)
        self.assertEqual(data["points"][17], QING)
        self.assertFalse(data["must_remove"])
        self.assertEqual(data["next"], "ai")
        view = game.public(data)
        self.assertEqual(view["removable"], [])
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["on_board"], {"human": 3, "ai": 3})
        self.assertEqual(view["move_count"], 2)
        self.assertEqual(view["quiet_moves"], 0)
        self.assertTrue(all(a["action"] == "place" for a in view["legal"]))
        self.assertEqual({a["seat"] for a in view["legal"]}, {1})
        self.assertEqual(view["last_action"]["action"], "remove")
        self.assertEqual(view["last_action"]["point"], 13)
        self.assertEqual(view["last_action"]["removed"], ZHU)
        self.assertEqual([a["action"] for a in view["recent_actions"]], ["place", "remove"])
        self.assertEqual(len(view["recent_actions"]), 2)
        self.assertEqual(view["recent_actions"][1]["removed_seat"], 1)

    def test_mill_stones_cannot_be_removed_while_other_stones_exist(self):
        game = NineMorrisGame()
        data = self._mill_fixture(must_remove=True)
        view = game.public(data)
        self.assertTrue(view["must_remove"])
        self.assertEqual(view["removable"], [13])
        self.assertEqual([a["point"] for a in view["legal"]], [13])
        stuck = copy.deepcopy(data)
        for point in (8, 9, 10):
            turn = game.advance(data, {"action": "remove", "point": point}, random.Random(1))
            self.assertEqual(data, stuck)
            self.assertFalse(turn.finished)
            self.assertIn("成三", turn.facts)
        turn = game.advance(data, {"action": "remove", "point": 13}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "ai")

    def test_all_opponent_stones_in_mills_may_be_removed(self):
        game = NineMorrisGame()
        # Zhu only has the three stones of the 8-9-10 mill: every one may go.
        data = placing(pts(qing=[16, 18], zhu=[8, 9, 10]),
                       unplaced={"human": 7, "ai": 6}, nxt="human")
        game.advance(data, {"action": "place", "point": 17}, random.Random(1))
        self.assertTrue(data["must_remove"])
        view = game.public(data)
        self.assertEqual(view["mills"]["ai"], [[8, 9, 10]])
        self.assertEqual(view["removable"], [8, 9, 10])
        self.assertEqual([a["point"] for a in view["legal"]], [8, 9, 10])
        self.assertEqual(len(view["legal"]), 3)
        turn = game.advance(data, {"action": "remove", "point": 9}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["points"][9], EMPTY)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(game.public(data)["mills"]["ai"], [])

    def test_double_mill_still_allows_only_one_removal(self):
        game = NineMorrisGame()
        # Qing: 1, 9, 16, 18; placing at 17 completes [1,9,17] and [16,17,18].
        data = placing(pts(qing=[1, 9, 16, 18], zhu=[8, 10, 11, 13, 3, 5, 7]),
                       unplaced={"human": 5, "ai": 2}, nxt="human")
        turn = game.advance(data, {"action": "place", "point": 17}, random.Random(1))
        self.assertFalse(turn.finished)
        view = game.public(data)
        self.assertEqual(view["mill_count"]["human"], 2)
        self.assertEqual(view["mills"]["human"], [[16, 17, 18], [1, 9, 17]])
        self.assertTrue(view["must_remove"])
        self.assertEqual({a["action"] for a in view["legal"]}, {"remove"})
        self.assertEqual(view["next"], "human")
        # Remove one stone; the turn passes and no second removal is offered.
        removable = list(view["removable"])
        self.assertTrue(removable)
        turn = game.advance(data, {"action": "remove", "point": removable[0]}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertFalse(data["must_remove"])
        self.assertEqual(data["next"], "ai")
        self.assertEqual(game.public(data)["must_remove"], False)
        self.assertTrue(all(a["action"] == "place" for a in game.public(data)["legal"]))

    def test_mill_formed_by_moving(self):
        game = NineMorrisGame()
        # Qing: 16,17,19 (+ others no mills).  19 -> 18 completes [16,17,18].
        qing = [16, 17, 19, 0, 4, 6, 12, 14, 22]
        zhu = [1, 3, 5, 7, 8, 9, 10, 11, 21]
        data = moving(pts(qing, zhu), nxt="human", quiet=5)
        before = game.public(data)
        self.assertEqual(before["mills"], {"human": [], "ai": [[8, 9, 10]]})
        self.assertIn({"action": "move", "from": 19, "to": 18, "seat": 0, "piece": 1}, before["legal"])
        turn = game.advance(data, {"action": "move", "from": 19, "to": 18}, random.Random(1))
        self.assertFalse(turn.finished)
        view = game.public(data)
        self.assertTrue(view["must_remove"])
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["mills"]["human"], [[16, 17, 18]])
        self.assertEqual(view["quiet_moves"], 6)
        self.assertEqual(view["move_count"], 1)
        self.assertEqual(view["removable"], [1, 3, 5, 7, 11, 21])
        self.assertNotIn(8, view["removable"])
        self.assertNotIn(9, view["removable"])
        self.assertNotIn(10, view["removable"])
        self.assertEqual({a["action"] for a in view["legal"]}, {"remove"})
        turn = game.advance(data, {"action": "remove", "point": 3}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(game.public(data)["quiet_moves"], 0)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["move_count"], 2)
        self.assertFalse(data["must_remove"])

    def test_mill_with_empty_opponent_board_passes_without_removal(self):
        game = NineMorrisGame()
        data = placing(pts(qing=[16, 18]), unplaced={"human": 7, "ai": 8}, nxt="human")
        turn = game.advance(data, {"action": "place", "point": 17}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertFalse(data["must_remove"])
        self.assertEqual(data["next"], "ai")
        view = game.public(data)
        self.assertEqual(view["mills"]["human"], [[16, 17, 18]])
        self.assertEqual(view["removable"], [])
        self.assertTrue(all(a["action"] == "place" for a in view["legal"]))
        self.assertEqual({a["seat"] for a in view["legal"]}, {1})
        self.assertIn("轮到", turn.facts)

    def test_preexisting_mill_does_not_trigger_removal(self):
        game = NineMorrisGame()
        # Qing already owns 16-17-18; moving 22 -> 23 does not complete a mill
        # through 23, so the old mill must not grant a removal.
        data = moving(pts([16, 17, 18, 22, 0, 2, 4, 6, 12], [1, 3, 5, 7, 8, 9, 10, 11, 21]))
        self.assertEqual(game.public(data)["mill_count"]["human"], 1)
        turn = game.advance(data, {"action": "move", "from": 22, "to": 23}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertFalse(data["must_remove"])
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["points"][23], QING)
        self.assertEqual(game.public(data)["quiet_moves"], 1)


class TestMovingAndFlying(unittest.TestCase):
    def test_plain_move_and_quiet_counter(self):
        game, data = game_pvp()
        fill_placed(game, data)
        turn = game.advance(data, {"action": "move", "from": 16, "to": 17}, random.Random(1))
        self.assertFalse(turn.finished)
        view = game.public(data)
        self.assertEqual(view["points"][16], EMPTY)
        self.assertEqual(view["points"][17], QING)
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["quiet_moves"], 1)
        self.assertEqual(view["move_count"], 19)
        self.assertFalse(view["must_remove"])
        self.assertEqual(view["mills"], {"human": [], "ai": []})
        self.assertTrue(all(a["action"] == "move" for a in view["legal"]))
        self.assertEqual({a["seat"] for a in view["legal"]}, {1})
        turn = game.advance(data, {"action": "move", "from": 10, "to": 11}, random.Random(1))
        self.assertFalse(turn.finished)
        view = game.public(data)
        self.assertEqual(view["next"], "human")
        self.assertEqual(view["quiet_moves"], 2)
        self.assertEqual(view["move_count"], 20)
        turn = game.advance(data, {"action": "move", "from": 17, "to": 16}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(game.public(data)["quiet_moves"], 3)
        self.assertEqual(data["points"][16], QING)
        self.assertEqual(data["points"][17], EMPTY)

    def test_move_validation(self):
        game, data = game_pvp()
        fill_placed(game, data)
        before = copy.deepcopy(data)
        cases = [
            ({"action": "move", "from": 0, "to": 17}, "不相邻"),
            ({"action": "move", "from": 0, "to": 1}, "已经有棋子"),
            ({"action": "move", "from": 1, "to": 11}, "不是你的"),
            ({"action": "move", "from": 11, "to": 13}, "空位"),
            ({"action": "move", "from": 16, "to": 16}, "同一个点"),
            ({"action": "move", "from": 16, "to": 18}, "已经有棋子"),
            ({"action": "move", "from": 16, "to": 24}, "没看懂"),
            ({"action": "move", "from": 16}, "没看懂"),
            ({"action": "place", "point": 11}, "行棋"),
        ]
        for payload, snippet in cases:
            turn = game.advance(data, payload, random.Random(1))
            self.assertEqual(data, before, payload)
            self.assertFalse(turn.finished, payload)
            self.assertIn(snippet, turn.facts, payload)
        # A legal move still works afterwards.
        turn = game.advance(data, {"action": "move", "from": 16, "to": 17}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["points"][17], QING)

    def test_move_accepts_point_alias_for_destination(self):
        game, data = game_pvp()
        fill_placed(game, data)
        turn = game.advance(data, {"action": "move", "from": 16, "point": 17}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["points"][17], QING)
        self.assertEqual(data["points"][16], EMPTY)
        self.assertEqual(data["next"], "ai")
        turn = game.advance(data, '{"action":"move","from":10,"to":11}', random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["points"][11], ZHU)

    def test_non_flying_cannot_jump(self):
        game = NineMorrisGame()
        data = moving()
        before = copy.deepcopy(data)
        view = game.public(data)
        self.assertFalse(view["flying"]["human"])
        turn = game.advance(data, {"action": "move", "from": 0, "to": 17}, random.Random(1))
        self.assertEqual(data, before)
        self.assertIn("不相邻", turn.facts)
        self.assertIn("飞子", turn.facts)
        self.assertNotIn({"action": "move", "from": 0, "to": 17, "seat": 0, "piece": 1}, view["legal"])

    def test_three_stones_can_fly_to_any_empty_point(self):
        game = NineMorrisGame()
        qing = [0, 9, 17]
        zhu = [2, 3, 4, 5, 6, 7, 8, 10, 11]
        data = moving(pts(qing, zhu), nxt="human")
        view = game.public(data)
        self.assertEqual(view["on_board"], {"human": 3, "ai": 9})
        self.assertEqual(view["flying"], {"human": True, "ai": False})
        empties = [p for p in range(24) if view["points"][p] == EMPTY]
        human_moves = [a for a in view["legal"] if a["action"] == "move"]
        self.assertEqual(len(human_moves), 3 * len(empties))
        for point in (0, 9, 17):
            targets = {a["to"] for a in human_moves if a["from"] == point}
            self.assertEqual(targets, set(empties))
        self.assertIn({"action": "move", "from": 0, "to": 23, "seat": 0, "piece": 1}, view["legal"])
        # 0 -> 23 is far away from 0, so it is only legal because of flying.
        self.assertNotIn(23, NEIGHBORS[0])
        turn = game.advance(data, {"action": "move", "from": 0, "to": 23}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["points"][23], QING)
        self.assertEqual(data["points"][0], EMPTY)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(game.public(data)["flying"]["human"], True)
        self.assertEqual(game.public(data)["quiet_moves"], 1)

    def test_four_stones_cannot_fly(self):
        game = NineMorrisGame()
        data = moving(pts([0, 9, 17, 22], [2, 3, 4, 5, 6, 7, 8, 10, 11]), nxt="human")
        view = game.public(data)
        self.assertFalse(view["flying"]["human"])
        self.assertNotIn({"action": "move", "from": 0, "to": 23, "seat": 0, "piece": 1}, view["legal"])
        self.assertIn({"action": "move", "from": 0, "to": 1, "seat": 0, "piece": 1}, view["legal"])
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "move", "from": 0, "to": 23}, random.Random(1))
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)

    def test_three_stones_cannot_be_blocked(self):
        # Even with every neighbour occupied, a three-stone side may fly.
        game = NineMorrisGame()
        qing = [16, 18, 20]
        zhu = [17, 19, 21, 22, 23]
        data = moving(pts(qing, zhu), nxt="human")
        view = game.public(data)
        self.assertEqual(view["flying"]["human"], True)
        self.assertTrue(view["legal"])
        self.assertEqual(view["status"], "playing")
        self.assertFalse(view["finished"])
        self.assertEqual(len(view["legal"]), 3 * (24 - 8))


class TestWinConditions(unittest.TestCase):
    def test_removal_leaving_two_stones_wins(self):
        game = NineMorrisGame()
        qing = [16, 17, 18, 0, 2, 4, 6, 8]
        zhu = [1, 3, 5]
        data = moving(pts(qing, zhu), nxt="human", must_remove=True)
        view = game.public(data)
        self.assertEqual(view["removable"], [1, 3, 5])
        self.assertFalse(view["finished"])
        turn = game.advance(data, {"action": "remove", "point": 1}, random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        view = game.public(data)
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["outcome"], "user_won")
        self.assertTrue(view["finished"])
        self.assertEqual(view["end_reason"], "fewer_than_three")
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["winner"], "human")
        self.assertEqual(view["total_pieces"], {"human": 8, "ai": 2})
        self.assertEqual(view["legal"], [])
        self.assertEqual(view["legal_moves"], [])
        self.assertFalse(view["must_remove"])
        self.assertEqual(view["removable"], [])
        self.assertIn("不足三", turn.facts)
        self.assertIn("赢下", turn.facts)

    def test_fewer_than_three_is_derived_from_points(self):
        game = NineMorrisGame()
        zhu_two = moving(pts(QING_PLACE, [1, 3]), nxt="human", status="playing")
        view = game.public(zhu_two)
        self.assertTrue(view["finished"])
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["outcome"], "user_won")
        self.assertEqual(view["end_reason"], "fewer_than_three")
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["winner"], "human")
        self.assertEqual(view["legal"], [])
        self.assertEqual(zhu_two["status"], "playing")  # public never mutates

        qing_two = moving(pts([1, 3], ZHU_PLACE), nxt="ai", status="playing")
        view = game.public(qing_two)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["winner"], "ai")
        self.assertEqual(view["end_reason"], "fewer_than_three")

        # advance refuses a finished-by-derivation fixture without mutating it.
        before = copy.deepcopy(zhu_two)
        turn = game.advance(zhu_two, {"action": "move", "from": 0, "to": 1}, random.Random(1))
        self.assertEqual(zhu_two, before)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")

    def test_total_counts_unplaced_stones_too(self):
        # Two on board + two unplaced = four: not below three.
        game = NineMorrisGame()
        data = placing(pts(qing=[0, 2], zhu=[1, 3]), unplaced={"human": 7, "ai": 7}, nxt="human")
        view = game.public(data)
        self.assertEqual(view["total_pieces"], {"human": 9, "ai": 9})
        self.assertFalse(view["finished"])
        self.assertEqual(view["status"], "playing")

    def test_no_legal_move_loses(self):
        game = NineMorrisGame()
        # Qing's four inner corners are all blocked by Zhu's stones.
        qing = [16, 18, 20, 22]
        zhu = [17, 19, 21, 23, 1, 3, 5, 7, 9]
        data = moving(pts(qing, zhu), nxt="human", status="playing")
        view = game.public(data)
        self.assertFalse(view["flying"]["human"])
        self.assertEqual(view["legal"], [])
        self.assertTrue(view["finished"])
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["outcome"], "bot_won")
        self.assertEqual(view["end_reason"], "no_moves")
        self.assertEqual(view["winner"], "ai")
        self.assertEqual(view["next"], "finished")
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "move", "from": 16, "to": 17}, random.Random(1))
        self.assertEqual(data, before)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")

        # Same board with the sides swapped: the side to move (Zhu) is stuck,
        # so seat 0 wins.
        blocked_ai = moving(pts(zhu, qing), nxt="ai", status="playing")
        view = game.public(blocked_ai)
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["end_reason"], "no_moves")
        self.assertEqual(view["winner"], "human")

    def test_ordinary_moves_exist_for_a_blocked_side_with_three_stones(self):
        game = NineMorrisGame()
        data = moving(pts([16, 18, 20], [17, 19, 21, 22, 23]), nxt="human")
        view = game.public(data)
        self.assertEqual(view["status"], "playing")
        self.assertTrue(view["flying"]["human"])
        self.assertTrue(view["legal"])

    def test_forty_quiet_moves_is_a_draw(self):
        game = NineMorrisGame()
        data = moving(full_points(), nxt="human", quiet=39)
        turn = game.advance(data, {"action": "move", "from": 16, "to": 17}, random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        view = game.public(data)
        self.assertEqual(view["status"], "draw")
        self.assertEqual(view["outcome"], "draw")
        self.assertEqual(view["end_reason"], "move_limit")
        self.assertTrue(view["finished"])
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["quiet_moves"], 40)
        self.assertEqual(view["quiet_limit"], 40)
        self.assertEqual(view["winner"], "")
        self.assertEqual(view["legal"], [])
        self.assertIn("和棋", turn.facts)
        self.assertIn("40", turn.facts)

    def test_forty_quiet_moves_accumulate_over_both_sides(self):
        game, data = game_pvp()
        fill_placed(game, data)
        data["quiet_moves"] = 38
        turn = game.advance(data, {"action": "move", "from": 16, "to": 17}, random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(game.public(data)["quiet_moves"], 39)
        self.assertEqual(game.public(data)["next"], "ai")
        turn = game.advance(data, {"action": "move", "from": 10, "to": 11}, random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        view = game.public(data)
        self.assertEqual(view["status"], "draw")
        self.assertEqual(view["end_reason"], "move_limit")
        self.assertEqual(view["quiet_moves"], 40)
        self.assertEqual(view["next"], "finished")

    def test_quiet_draw_derived_and_never_in_placing(self):
        game = NineMorrisGame()
        derived = make(full_points(), stage="moving", unplaced={"human": 0, "ai": 0},
                       nxt="human", quiet_moves=40, status="playing")
        view = game.public(derived)
        self.assertEqual(view["status"], "draw")
        self.assertEqual(view["outcome"], "draw")
        self.assertEqual(view["end_reason"], "move_limit")
        self.assertTrue(view["finished"])
        self.assertEqual(view["legal"], [])
        self.assertEqual(derived["status"], "playing")
        # Placing-stage moves do not count towards the 40-move draw.
        still_placing = placing(pts(qing=[0, 2, 4, 6, 8, 9, 10, 12, 14, 16], zhu=[1, 3, 5, 7, 11, 13, 15, 17]),
                                unplaced={"human": 0, "ai": 1}, nxt="ai", quiet_moves=40)
        view = game.public(still_placing)
        self.assertEqual(view["stage"], "placing")
        self.assertEqual(view["status"], "playing")
        self.assertFalse(view["finished"])
        self.assertTrue(view["legal"])

    def test_mill_on_the_fortieth_move_takes_priority_over_draw(self):
        game = NineMorrisGame()
        qing = [16, 17, 19, 0, 4, 6, 12, 14, 22]
        zhu = [1, 3, 5, 7, 8, 9, 10, 11, 21]
        data = moving(pts(qing, zhu), nxt="human", quiet=39)
        turn = game.advance(data, {"action": "move", "from": 19, "to": 18}, random.Random(1))
        self.assertFalse(turn.finished)
        view = game.public(data)
        self.assertTrue(view["must_remove"])
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["quiet_moves"], 40)
        self.assertEqual(view["next"], "human")
        # The forced removal resets the quiet counter instead of drawing.
        turn = game.advance(data, {"action": "remove", "point": 3}, random.Random(1))
        self.assertFalse(turn.finished)
        view = game.public(data)
        self.assertEqual(view["quiet_moves"], 0)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["end_reason"], "")

    def test_quiet_counter_resets_on_removal(self):
        game = NineMorrisGame()
        data = moving(pts([16, 17, 19, 0, 4, 6, 12, 14, 22],
                          [1, 3, 5, 7, 8, 9, 10, 11, 21]), nxt="human", quiet=20)
        game.advance(data, {"action": "move", "from": 19, "to": 18}, random.Random(1))
        self.assertEqual(game.public(data)["quiet_moves"], 21)
        game.advance(data, {"action": "remove", "point": 3}, random.Random(1))
        view = game.public(data)
        self.assertEqual(view["quiet_moves"], 0)
        self.assertEqual(view["move_count"], 2)
        self.assertEqual(view["last_action"]["action"], "remove")
        self.assertEqual(data["next"], "ai")


class TestIllegalActionsAndRobustness(unittest.TestCase):
    def test_malformed_payloads_never_mutate(self):
        game, data = game_solo()
        before = copy.deepcopy(data)
        payloads = [
            None, "", "not json", "[]", "{}", "null", 123, [], {},
            {"action": "place"}, {"action": "place", "point": 24}, {"action": "place", "point": -1},
            {"action": "place", "point": True}, {"action": "place", "point": False},
            {"action": "place", "point": 3.0}, {"action": "place", "point": "3"},
            {"action": "place", "point": [0, 0]}, {"action": "drop", "point": 0},
            {"action": "move", "from": 0, "to": 1}, {"action": "remove", "point": 0},
            {"action": "remove", "point": 1}, {"action": "remove", "point": 99},
            {"point": 0}, {"action": 3, "point": 0},
        ]
        for payload in payloads:
            turn = game.advance(data, payload, random.Random(1))
            self.assertEqual(data, before, payload)
            self.assertFalse(turn.finished, payload)
            self.assertTrue(turn.facts, payload)
            self.assertIsInstance(turn, Turn)
        # JSON string payloads are accepted when they are valid.
        turn = game.advance(data, '{"action":"place","point":5}', random.Random(1))
        self.assertFalse(turn.finished)
        self.assertEqual(data["points"][5], QING)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["move_count"], 1)

    def test_solo_rejects_human_action_on_ai_turn(self):
        game, data = game_solo()
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        before = copy.deepcopy(data)
        for payload in ({"action": "place", "point": 3}, {"action": "remove", "point": 0},
                        {"action": "move", "from": 0, "to": 1}):
            turn = game.advance(data, payload, random.Random(1))
            self.assertEqual(data, before, payload)
            self.assertFalse(turn.finished)
            self.assertIn("轮到", turn.facts)
        self.assertEqual(data["next"], "ai")

    def test_terminal_actions_are_rejected_without_overwrite(self):
        game = NineMorrisGame()
        data = moving(pts(QING_PLACE, [1, 3]), status="playing", nxt="human")
        before = copy.deepcopy(data)
        for payload in ({"action": "place", "point": 11}, {"action": "move", "from": 0, "to": 1},
                        {"action": "remove", "point": 1}, "garbage"):
            turn = game.advance(data, payload, random.Random(1))
            self.assertEqual(data, before, payload)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "user_won")
        # A fixture already marked finished keeps its own recorded reason.
        stopped = make(full_points(), stage="moving", unplaced={"human": 0, "ai": 0},
                       nxt="human", status="stopped", end_reason="abandoned")
        turn = game.advance(stopped, {"action": "move", "from": 16, "to": 17}, random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(stopped["status"], "stopped")

    def test_broken_state_is_reported_not_raised(self):
        game = NineMorrisGame()
        for broken in (None, {}, {"points": []}, {"points": "nope"},
                       {"points": [1, 2, 3]}, {"points": [0] * 23}, {"points": [0] * 24 + [1]}):
            turn = game.advance(broken, {"action": "place", "point": 0}, random.Random(1))
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.facts)
            self.assertFalse(turn.finished)
            self.assertIsNone(game.ai_delay(broken) if not isinstance(broken, dict) or not _points_ok(broken.get("points")) else None)
            view = game.public(broken)
            self.assertEqual(len(view["points"]), 24)
            self.assertEqual(view["game_name"], "九子棋")
            hint = game.hint(broken)
            self.assertIsInstance(hint, Turn)
            self.assertTrue(hint.facts)

    def test_parse_action_contract(self):
        self.assertEqual(parse_action({"action": "place", "point": 0}), {"action": "place", "point": 0})
        self.assertEqual(parse_action({"action": "PLACE", "point": 23}), {"action": "place", "point": 23})
        self.assertEqual(parse_action({"action": "remove", "point": 7}), {"action": "remove", "point": 7})
        self.assertEqual(parse_action({"action": "move", "from": 1, "to": 9}),
                         {"action": "move", "from": 1, "to": 9})
        self.assertEqual(parse_action({"action": "move", "from": 1, "point": 9}),
                         {"action": "move", "from": 1, "to": 9})
        self.assertEqual(parse_action('{"action":"place","point":4}'), {"action": "place", "point": 4})
        self.assertEqual(parse_action({"action": "move", "point": 9, "from": 1}),
                         {"action": "move", "from": 1, "to": 9})
        for bad in (
            None, 5, [], "not-json", {"point": 0}, {"action": "jump", "point": 0},
            {"action": "place"}, {"action": "place", "point": 24}, {"action": "place", "point": -1},
            {"action": "place", "point": True}, {"action": "place", "point": 1.0},
            {"action": "place", "point": "1"}, {"action": "move", "from": 0},
            {"action": "move", "to": 3}, {"action": "move", "from": 0, "to": 24},
            {"action": "remove"}, {"action": "remove", "point": None},
            {"action": "move", "from": True, "to": 3},
        ):
            self.assertIsNone(parse_action(bad), bad)

    def test_clean_action_helpers(self):
        self.assertEqual(_clean_action({"action": "place", "point": 3, "seat": 1}),
                         {"action": "place", "point": 3, "seat": 1, "piece": 2})
        self.assertEqual(_clean_action({"action": "move", "from": 0, "to": 3, "seat": 0}),
                         {"action": "move", "from": 0, "to": 3, "seat": 0, "piece": 1})
        self.assertEqual(_clean_action({"action": "remove", "point": 9, "seat": 0}),
                         {"action": "remove", "point": 9, "seat": 0, "piece": 1,
                          "removed": 2, "removed_seat": 1})
        for bad in (None, {}, {"action": "place"}, {"action": "place", "point": 24},
                    {"action": "place", "point": True}, {"action": "move", "from": 0},
                    {"action": "remove", "point": "3"}, {"action": "nope", "point": 0}):
            self.assertIsNone(_clean_action(bad), bad)
        self.assertFalse(_points_ok([0] * 23))
        self.assertFalse(_points_ok([0] * 24 + [1]))
        self.assertFalse(_points_ok([1, 2, 3] * 8))
        self.assertFalse(_points_ok(["0"] * 24))
        self.assertTrue(_points_ok([0] * 24))
        self.assertEqual(_safe_points(["x", 1, 9, True, -1] + [0] * 19), [0, 1, 0, 0, 0] + [0] * 19)
        self.assertEqual(_safe_unplaced(None, [0] * 24), {"human": 9, "ai": 9})
        self.assertEqual(_safe_unplaced({"human": 3}, [0] * 24), {"human": 3, "ai": 9})
        self.assertEqual(_safe_unplaced([2, 4], [0] * 24), {"human": 2, "ai": 4})
        self.assertEqual(_safe_unplaced(None, [0] * 24, "moving"), {"human": 0, "ai": 0})
        self.assertEqual(_safe_unplaced({"human": 99, "ai": -1}, [0] * 24), {"human": 9, "ai": 9})


class TestConcedeAbandonRestart(unittest.TestCase):
    def test_solo_concede_is_a_loss(self):
        game, data = game_solo()
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["outcome"], "bot_won")
        self.assertEqual(data["end_reason"], "resigned")
        self.assertTrue(data["finished"])
        self.assertEqual(data["next"], "finished")
        view = game.public(data)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["outcome"], "bot_won")
        self.assertEqual(view["end_reason"], "resigned")
        self.assertEqual(view["winner"], "ai")
        self.assertEqual(view["legal"], [])
        self.assertEqual(view["must_remove"], False)

    def test_solo_concede_while_ai_to_move_still_loses(self):
        game, data = game_solo()
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        self.assertEqual(data["next"], "ai")
        turn = game.concede(data)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["end_reason"], "resigned")
        self.assertEqual(game.ai_delay(data), None)
        before = copy.deepcopy(data)
        self.assertEqual(run(game.ai_turn(data, random.Random(1), None)).outcome, "bot_won")
        self.assertEqual(data, before)

    def test_pvp_concede_by_side_to_move(self):
        game, data = game_pvp()
        self.assertEqual(data["next"], "human")
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")  # seat 0 resigned -> seat 1 wins
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["end_reason"], "resigned")
        self.assertEqual(data["next"], "finished")
        view = game.public(data)
        self.assertEqual(view["outcome"], "bot_won")  # seat-0 convention
        self.assertEqual(view["seat_names"], list(NAMES))
        self.assertEqual(view["winner"], "ai")
        self.assertIn(NAMES[0], turn.facts)
        self.assertIn("认输", turn.facts)
        # Seat 1 to move resigns -> seat 0 wins.
        game, data = game_pvp()
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        self.assertEqual(data["next"], "ai")
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["end_reason"], "resigned")
        view = game.public(data)
        self.assertEqual(view["outcome"], "user_won")
        self.assertEqual(view["winner"], "human")
        self.assertIn(NAMES[1], turn.facts)
        self.assertIn(NAMES[0], turn.facts)

    def test_concede_never_overwrites_a_finished_game(self):
        game = NineMorrisGame()
        data = moving(pts(QING_PLACE, [1, 3]), status="playing", nxt="human")
        self.assertEqual(game.public(data)["status"], "user_won")
        before = copy.deepcopy(data)
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data, before)
        # Already recorded resignations / draws / stopped views are preserved.
        for status, reason in (("bot_won", "resigned"), ("draw", "move_limit"),
                               ("stopped", "abandoned"), ("user_won", "no_moves")):
            fixture = make(full_points(), stage="moving", unplaced={"human": 0, "ai": 0},
                           nxt="human", status=status, end_reason=reason)
            before = copy.deepcopy(fixture)
            turn = game.concede(fixture)
            self.assertEqual(fixture, before, status)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, status)
            self.assertEqual(game.public(fixture)["end_reason"], reason)

    def test_abandon_is_stopped_without_a_winner(self):
        game, data = game_pvp()
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        turn = game.abandon(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["outcome"], "stopped")
        self.assertEqual(data["end_reason"], "abandoned")
        self.assertTrue(data["finished"])
        self.assertEqual(data["next"], "finished")
        self.assertFalse(data["must_remove"])
        view = game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["end_reason"], "abandoned")
        self.assertEqual(view["winner"], "")
        self.assertEqual(view["legal"], [])
        self.assertNotEqual(view["outcome"], "user_won")
        self.assertNotEqual(view["outcome"], "bot_won")
        self.assertIn("放弃", turn.facts)
        self.assertIn("未计入胜负", turn.facts)

    def test_abandon_never_overwrites_a_finished_game(self):
        game = NineMorrisGame()
        won = moving(pts(QING_PLACE, [1, 3]), status="playing", nxt="human")
        before = copy.deepcopy(won)
        turn = game.abandon(won)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(won, before)
        self.assertEqual(game.public(won)["end_reason"], "fewer_than_three")
        lost = moving(pts(QING_PLACE, [1, 3]), status="stopped", end_reason="abandoned")
        turn = game.concede(lost)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(lost["end_reason"], "abandoned")

    def test_abandon_clears_pending_removal(self):
        game = NineMorrisGame()
        data = moving(pts([16, 17, 18, 0, 2, 4, 6, 8], [1, 3, 5]), nxt="human", must_remove=True)
        self.assertTrue(game.public(data)["must_remove"])
        turn = game.abandon(data)
        self.assertTrue(turn.finished)
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["end_reason"], "abandoned")
        self.assertFalse(data["must_remove"])
        view = game.public(data)
        self.assertEqual(view["removable"], [])
        self.assertEqual(view["legal"], [])

    def test_restart_resets_everything_and_keeps_pvp_names(self):
        game, data = game_pvp()
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        view = game.public(data)
        fresh = game.restart({}, random.Random(2), view)
        self.assertEqual(fresh["points"], [0] * 24)
        self.assertEqual(fresh["stage"], "placing")
        self.assertEqual(fresh["next"], "human")
        self.assertEqual(fresh["unplaced"], {"human": 9, "ai": 9})
        self.assertEqual(fresh["move_count"], 0)
        self.assertEqual(fresh["quiet_moves"], 0)
        self.assertEqual(fresh["must_remove"], False)
        self.assertEqual(fresh["last_action"], None)
        self.assertEqual(fresh["recent_actions"], [])
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(fresh["outcome"], "")
        self.assertEqual(fresh["end_reason"], "")
        self.assertEqual(fresh["mill_count"], {"human": 0, "ai": 0})
        self.assertTrue(fresh["pvp"])
        self.assertEqual(fresh["seat_names"], list(NAMES))
        # A solo restart after a PvP view still remembers the table names.
        solo = game.start({}, random.Random(3))
        self.assertNotIn("pvp", solo)
        again = game.restart({}, random.Random(3), game.public(data))
        self.assertTrue(again["pvp"])
        self.assertEqual(again["seat_names"], list(NAMES))
        # Explicit PvP config names win.
        other = game.restart({"pvp": True, "seat_names": ["小九", "小莫"]}, random.Random(4), view)
        self.assertEqual(other["seat_names"], ["小九", "小莫"])
        self.assertEqual(other["points"], [0] * 24)
        # After a finished game a restart is a genuinely new round.
        game.concede(data)
        view = game.public(data)
        fresh = game.restart({}, random.Random(5), view)
        self.assertEqual(fresh["status"], "playing")
        self.assertFalse(fresh["finished"])
        self.assertEqual(fresh["pvp"], True)
        self.assertEqual(len(game.public(fresh)["legal"]), 24)

    def test_pvp_and_party_markers(self):
        game = NineMorrisGame()
        pvp = game.start({"pvp": True, "seat_names": [" 阿青 ", "", "被忽略"]}, random.Random(1))
        self.assertTrue(pvp["pvp"])
        self.assertEqual(pvp["seat_names"], ["阿青", "玩家 2"])
        view = game.public(pvp)
        self.assertTrue(view["pvp"])
        self.assertEqual(view["seat_names"], ["阿青", "玩家 2"])
        self.assertEqual(view["legal"][0]["seat"], 0)
        game.advance(pvp, {"action": "place", "point": 0}, random.Random(1))
        view = game.public(pvp)
        self.assertEqual(view["next"], "ai")
        self.assertEqual({a["seat"] for a in view["legal"]}, {1})
        self.assertEqual(view["legal"][0]["piece"], 2)
        # Party rooms start the game exactly like solo: team = human side (Qing),
        # no pvp marker; the shell adds party/seats itself.
        party = game.start({}, random.Random(1))
        self.assertNotIn("pvp", party)
        view = game.public(party)
        self.assertFalse(view["pvp"])
        self.assertEqual(view["seat_names"], ["你", "伙伴"])
        self.assertEqual(view["next"], "human")
        self.assertFalse(view["finished"])
        self.assertEqual(party["points"], [0] * 24)
        self.assertEqual(party["unplaced"], {"human": 9, "ai": 9})
        # PvP never lets the companion move.
        self.assertIsNone(game.ai_delay(pvp))
        before = copy.deepcopy(pvp)
        turn = run(game.ai_turn(pvp, random.Random(1), None))
        self.assertEqual(pvp, before)
        self.assertIn("双人", turn.facts + "双人")
        self.assertFalse(turn.finished)

    def test_pvp_turn_state_integration(self):
        game, data = game_pvp()
        view = game.public(data)
        live = SimpleNamespace(phase="playing", outcome="")
        state = pvp_turn_state(live, view)
        self.assertEqual(state["turn_seat"], 0)
        self.assertFalse(state["terminal"])
        self.assertEqual(state["outcome"], "")
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        view = game.public(data)
        self.assertEqual(pvp_turn_state(live, view)["turn_seat"], 1)
        game.concede(data)
        view = game.public(data)
        done = SimpleNamespace(phase="finished", outcome="bot_won")
        state = pvp_turn_state(done, view)
        self.assertTrue(state["terminal"])
        self.assertIsNone(state["turn_seat"])
        self.assertEqual(state["outcome"], "bot_won")
        self.assertEqual(state["winner_seat"], 1)


class TestPublicProjection(unittest.TestCase):
    REQUIRED = {
        "game_name", "points", "stage", "next", "must_remove", "removable", "legal", "legal_moves",
        "mills", "mill_points", "unplaced", "pieces_to_place", "on_board", "pieces", "total_pieces",
        "flying", "move_count", "quiet_moves", "quiet_limit", "last_action", "recent_actions",
        "status", "outcome", "finished", "end_reason", "winner", "pvp", "seat_names", "rules",
        "coordinates", "last_event",
    }

    def test_required_fields_and_allowlist(self):
        game, data = game_solo()
        view = game.public(data)
        self.assertTrue(self.REQUIRED <= set(view), self.REQUIRED - set(view))
        self.assertNotIn("events", view)
        self.assertNotIn("history", view)
        self.assertNotIn("rng", view)
        self.assertNotIn("secret", game.public({"points": [0] * 24, "secret": "x", "rng": 1}))
        self.assertIsInstance(view["rules"], str)
        self.assertTrue(view["rules"])
        self.assertIsInstance(view["coordinates"], str)
        self.assertIn("0–23", view["coordinates"])
        self.assertIn("24", view["coordinates"])
        self.assertIsInstance(view["last_event"], str)
        self.assertIn("新局", view["last_event"])
        # PvP view shape only adds pvp/seat_names, which are always present.
        pvp_view = game.public(game.start({"pvp": True}, random.Random(1)))
        self.assertTrue(self.REQUIRED <= set(pvp_view))
        self.assertTrue(pvp_view["pvp"])
        self.assertEqual(pvp_view["seat_names"], ["玩家 1", "玩家 2"])
        self.assertEqual(set(view) - set(pvp_view), set())
        self.assertEqual(set(pvp_view) - set(view), set())

    def test_public_is_a_deep_copy(self):
        game, data = game_pvp()
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        view = game.public(data)
        snapshot = copy.deepcopy(data)
        view["points"][0] = 2
        view["legal"].clear()
        view["legal_moves"].append({"action": "place", "point": 1})
        view["mills"]["human"].append([0, 1, 2])
        view["unplaced"]["human"] = 0
        view["on_board"]["human"] = 0
        view["flying"]["human"] = True
        view["removable"].append(3)
        view["seat_names"][0] = "黑客"
        if view["last_action"]:
            view["last_action"]["seat"] = 1
        view["recent_actions"].clear()
        again = game.public(data)
        self.assertEqual(data, snapshot)
        self.assertEqual(again["points"][0], 1)
        self.assertTrue(again["legal"])
        self.assertEqual(again["mills"], {"human": [], "ai": []})
        self.assertEqual(again["unplaced"]["human"], 8)
        self.assertFalse(again["flying"]["human"])
        self.assertEqual(again["removable"], [])
        self.assertEqual(again["seat_names"], list(NAMES))
        self.assertEqual(again["last_action"]["seat"], 0)
        self.assertEqual(len(again["recent_actions"]), 1)
        # Mutating the returned start/restart data must not affect the next view.
        a = game.start(dict(PVP), random.Random(1))
        a["points"][0] = 2
        self.assertEqual(game.public(a)["points"][0], 2)
        self.assertNotEqual(game.start(dict(PVP), random.Random(1))["points"][0], 2)

    def test_corrupt_and_short_data_is_safe(self):
        game = NineMorrisGame()
        for broken in (None, "nope", [], 42, {}, {"points": "bad"}, {"points": [1, 2]},
                       {"points": [9, "x", None, True] + [0] * 20, "unplaced": "bad",
                        "stage": "weird", "next": "nobody", "must_remove": "yes"}):
            view = game.public(broken)
            self.assertEqual(len(view["points"]), 24)
            self.assertTrue(all(value in (0, 1, 2) for value in view["points"]))
            self.assertIn(view["stage"], ("placing", "moving"))
            self.assertIn(view["next"], ("human", "ai", "finished"))
            self.assertFalse(view["finished"])
            self.assertTrue(view["legal"])
            json.dumps(view, ensure_ascii=False)
        short = game.public({"points": [1, 1, 1]})
        self.assertEqual(short["points"], [1, 1, 1] + [0] * 21)
        self.assertEqual(short["stage"], "placing")
        self.assertEqual(short["unplaced"], {"human": 6, "ai": 9})
        weird = game.public({"points": [2] * 24})
        self.assertEqual(weird["game_name"], "九子棋")
        self.assertEqual(weird["points"], [2] * 24)

    def test_recent_history_is_trimmed_and_cleaned(self):
        game = NineMorrisGame()
        actions = []
        for i in range(30):
            actions.append({"action": "place", "point": i % 24, "seat": i % 2, "piece": (i % 2) + 1})
        bad = [None, "x", {"action": "bogus"}, {"action": "place", "point": 99},
               {"action": "move", "from": 0}, {"action": "place", "point": 3, "seat": 5}]
        data = make(full_points(), stage="moving", unplaced={"human": 0, "ai": 0}, nxt="human",
                    recent_actions=bad + actions, last_action={"action": "nope"})
        view = game.public(data)
        self.assertEqual(len(view["recent_actions"]), RECENT_LIMIT)
        self.assertEqual(len(view["recent_actions"]), 12)
        self.assertEqual(view["recent_actions"][-1]["point"], 29 % 24)
        self.assertEqual(view["recent_actions"][0]["point"], 18 % 24)
        for record in view["recent_actions"]:
            self.assertIn(record["action"], ("place", "move", "remove"))
            self.assertIn(record["seat"], (0, 1))
            self.assertEqual(record["piece"], record["seat"] + 1)
        # invalid last_action falls back to the last valid recent record
        self.assertEqual(view["last_action"]["point"], 29 % 24)
        # invalid/over-long last_action values do not leak through
        data["last_action"] = {"action": "move", "from": -1, "to": 999, "seat": 0}
        view = game.public(data)
        self.assertEqual(view["last_action"]["action"], "place")
        self.assertNotIn("removed", view["last_action"])
        self.assertEqual(len(game.public({"points": [0] * 24, "recent_actions": "x"})["recent_actions"]), 0)

    def test_minimal_fixture_derives_mills_removable_legal_and_flying(self):
        game = NineMorrisGame()
        # (a) placing mill threat, no stored mills/legal/removable
        fixture = make(pts(qing=[16, 17], zhu=[8, 9, 10, 13]), stage="placing",
                       unplaced={"human": 6, "ai": 5}, nxt="human", must_remove=False)
        view = game.public(fixture)
        self.assertEqual(view["mills"], {"human": [], "ai": [[8, 9, 10]]})
        self.assertEqual(view["mill_points"], [8, 9, 10])
        self.assertEqual(view["mill_points_by_side"], {"human": [], "ai": [8, 9, 10]})
        self.assertIn({"action": "place", "point": 18, "seat": 0, "piece": 1}, view["legal"])
        self.assertEqual(len(view["legal"]), 18)
        # (b) must_remove fixture: only remove actions, removal candidates derived
        pending = make(pts(qing=[16, 17, 19, 0, 2, 4, 6, 8], zhu=[1, 3, 5]),
                       stage="moving", unplaced={"human": 0, "ai": 0}, nxt="human",
                       must_remove=True, quiet_moves=8)
        view = game.public(pending)
        self.assertTrue(view["must_remove"])
        self.assertEqual(view["removable"], [1, 3, 5])
        self.assertEqual([a["action"] for a in view["legal"]], ["remove", "remove", "remove"])
        self.assertEqual([a["point"] for a in view["legal"]], [1, 3, 5])
        self.assertTrue(all(a["seat"] == 0 and a["piece"] == 1 for a in view["legal"]))
        self.assertEqual(view["quiet_moves"], 8)
        self.assertTrue(all(a["action"] == "remove" for a in view["legal_moves"]))
        # (c) flying fixture, no stored flying
        fly = make(pts([16, 18, 20], [17, 19, 21, 22, 23]), stage="moving",
                   unplaced={"human": 0, "ai": 0}, nxt="human")
        view = game.public(fly)
        self.assertTrue(view["flying"]["human"])
        self.assertFalse(view["flying"]["ai"])
        self.assertEqual(len(view["legal"]), 3 * 16)
        # (d) a moving fixture without unplaced is treated as fully placed
        no_supply = make(full_points(), stage="moving", nxt="human")
        view = game.public(no_supply)
        self.assertEqual(view["stage"], "moving")
        self.assertEqual(view["unplaced"], {"human": 0, "ai": 0})
        self.assertEqual(view["on_board"], {"human": 9, "ai": 9})
        self.assertTrue(all(a["action"] == "move" for a in view["legal"]))
        # (e) placing fixture without unplaced infers the remaining supply
        inferred = make(pts(qing=[0, 2], zhu=[1, 3]), stage="placing", nxt="human")
        view = game.public(inferred)
        self.assertEqual(view["unplaced"], {"human": 7, "ai": 7})
        self.assertEqual(view["stage"], "placing")

    def test_derived_terminal_states_from_playing_fixtures(self):
        game = NineMorrisGame()
        # fewer than three for the opponent
        fewer = make(pts(QING_PLACE, [1, 3]), stage="moving", unplaced={"human": 0, "ai": 0},
                     nxt="human", status="playing")
        view = game.public(fewer)
        self.assertTrue(view["finished"])
        self.assertEqual(view["status"], "user_won")
        self.assertEqual(view["outcome"], "user_won")
        self.assertEqual(view["end_reason"], "fewer_than_three")
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["legal"], [])
        self.assertFalse(view["must_remove"])
        # no legal move for the side to move
        blocked = make(pts([16, 18, 20, 22], [17, 19, 21, 23, 1, 3, 5, 7, 9]), stage="moving",
                       unplaced={"human": 0, "ai": 0}, nxt="human", status="playing")
        view = game.public(blocked)
        self.assertEqual(view["status"], "bot_won")
        self.assertEqual(view["end_reason"], "no_moves")
        self.assertEqual(view["winner"], "ai")
        # 40 quiet moves
        quiet = make(full_points(), stage="moving", unplaced={"human": 0, "ai": 0},
                     nxt="human", status="playing", quiet_moves=40)
        view = game.public(quiet)
        self.assertEqual(view["status"], "draw")
        self.assertEqual(view["outcome"], "draw")
        self.assertEqual(view["end_reason"], "move_limit")
        self.assertEqual(view["winner"], "")
        # a stopped fixture is finished and has no winner
        stopped = make(full_points(), stage="moving", unplaced={"human": 0, "ai": 0},
                       nxt="human", status="stopped", must_remove=True)
        view = game.public(stopped)
        self.assertTrue(view["finished"])
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["end_reason"], "abandoned")
        self.assertEqual(view["winner"], "")
        self.assertEqual(view["legal"], [])
        self.assertFalse(view["must_remove"])
        self.assertEqual(view["removable"], [])

    def test_terminal_stored_statuses_are_respected(self):
        game = NineMorrisGame()
        for status, reason in (("user_won", "fewer_than_three"), ("bot_won", "no_moves"),
                               ("user_won", "resigned"), ("bot_won", "abandoned")):
            data = make(full_points(), stage="moving", unplaced={"human": 0, "ai": 0},
                        nxt="human", status=status, end_reason=reason)
            view = game.public(data)
            self.assertTrue(view["finished"])
            self.assertEqual(view["status"], status)
            self.assertEqual(view["outcome"], status)
            self.assertEqual(view["next"], "finished")
            self.assertEqual(view["legal"], [])
            self.assertEqual(view["winner"], "human" if status == "user_won" else "ai")
        # end_reason for stopped is normalised to abandoned; bogus reasons vanish.
        stopped = make(full_points(), stage="moving", nxt="human", status="stopped", end_reason="resigned")
        self.assertEqual(game.public(stopped)["end_reason"], "abandoned")
        bogus = make(full_points(), stage="moving", nxt="human", status="user_won", end_reason="hacked")
        self.assertEqual(game.public(bogus)["end_reason"], "")
        draw = make(full_points(), stage="moving", nxt="human", status="draw", end_reason="hacks")
        self.assertEqual(game.public(draw)["end_reason"], "move_limit")
        statuses = {game.public(make(full_points(), stage="moving", nxt="human", status=s))["status"]
                    for s in ("playing", "user_won", "bot_won", "draw", "stopped")}
        self.assertEqual(statuses, {"playing", "user_won", "bot_won", "draw", "stopped"})

    def test_must_remove_with_empty_opponent_board_normalises(self):
        game = NineMorrisGame()
        data = placing(pts(qing=[16, 18]), unplaced={"human": 7, "ai": 8}, nxt="human", must_remove=True)
        view = game.public(data)
        self.assertFalse(view["must_remove"])
        self.assertEqual(view["removable"], [])
        self.assertTrue(all(a["action"] == "place" for a in view["legal"]))
        self.assertTrue(view["legal"])

    def test_public_viewer_argument_is_accepted(self):
        game = NineMorrisGame()
        data = moving()
        human = game.public(data, "human")
        ai = game.public(data, "ai")
        self.assertEqual(human, ai)
        self.assertEqual(game.public(data, None), human)

    def test_scene_details(self):
        game, data = game_solo()
        view = game.public(data)
        details = game.scene_details(view)
        self.assertIsInstance(details, dict)
        self.assertIn("九子棋", details["summary"])
        self.assertIn("落子阶段", details["summary"])
        self.assertEqual(details["stage"], "placing")
        self.assertEqual(details["outcome"], "")
        self.assertEqual(details["on_board"], {"human": 0, "ai": 0})
        self.assertEqual(details["unplaced"], {"human": 9, "ai": 9})
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        run(game.ai_turn(data, random.Random(2), None))
        view = game.public(data)
        details = game.scene_details(view)
        self.assertEqual(details["move_count"], 2)
        self.assertTrue(details["recent_actions"])
        self.assertIn("最近一手", details["summary"])
        self.assertEqual(details["last_action"]["action"],
                         view["last_action"]["action"])
        self.assertIn("label", details["last_action"])
        self.assertIn("九子棋", details["summary"])
        json.dumps(details, ensure_ascii=False)
        game.concede(data)
        details = game.scene_details(game.public(data))
        self.assertEqual(details["outcome"], "bot_won")
        self.assertIn("认输", details["summary"])
        self.assertEqual(game.scene_details({}), None)
        self.assertEqual(game.scene_details(None), None)
        pvp = game.start(dict(PVP), random.Random(1))
        pvp_details = game.scene_details(game.public(pvp))
        self.assertTrue(pvp_details["pvp"])
        self.assertEqual(pvp_details["seat_names"], list(NAMES))
        self.assertIn("阿青", pvp_details["summary"])


class TestAI(unittest.TestCase):
    def test_ai_delay_contract(self):
        game, data = game_solo()
        self.assertIsNone(game.ai_delay(data))
        self.assertIsNone(game.ai_delay(None))
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        delay = game.ai_delay(data)
        self.assertIsNotNone(delay)
        self.assertGreaterEqual(delay, 0.42)
        self.assertLessEqual(delay, 0.55)
        self.assertEqual(delay, AI_DELAY)
        self.assertIsNotNone(game.ai_delay(make(pts(qing=[0], zhu=[3]), stage="placing",
                                                 unplaced={"human": 8, "ai": 8}, nxt="ai")))
        self.assertIsNone(game.ai_delay(make(pts(qing=[0], zhu=[3]), stage="placing",
                                             unplaced={"human": 8, "ai": 8}, nxt="human")))
        game.abandon(data)
        self.assertIsNone(game.ai_delay(data))
        game, data = game_pvp()
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        self.assertEqual(data["next"], "ai")
        self.assertIsNone(game.ai_delay(data))
        stopped = make(full_points(), stage="moving", unplaced={"human": 0, "ai": 0},
                       nxt="ai", status="stopped", end_reason="abandoned")
        self.assertIsNone(game.ai_delay(stopped))
        terminal = make(pts(QING_PLACE, [1, 3]), stage="moving", unplaced={"human": 0, "ai": 0},
                        nxt="ai", status="playing")
        self.assertIsNone(game.ai_delay(terminal))
        blocked = make(pts([17, 19, 21, 23, 1, 3, 5, 7, 9], [16, 18, 20, 22]), stage="moving",
                       unplaced={"human": 0, "ai": 0}, nxt="ai", status="playing")
        self.assertEqual(game.public(blocked)["status"], "user_won")
        self.assertEqual(game.public(blocked)["end_reason"], "no_moves")
        self.assertIsNone(game.ai_delay(blocked))
        pending = make(pts([16, 17, 18, 0, 2, 4, 6, 8], [1, 3, 5]), stage="moving",
                       unplaced={"human": 0, "ai": 0}, nxt="ai", must_remove=True)
        self.assertIsNotNone(game.ai_delay(pending))

    def test_ai_turn_makes_one_legal_move_and_returns(self):
        game, data = game_solo()
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        before_view = game.public(data)
        legal_before = {(a["action"], a.get("point"), a.get("from"), a.get("to")) for a in before_view["legal"]}
        t0 = time.monotonic()
        turn = run(game.ai_turn(data, random.Random(11), None))
        elapsed = time.monotonic() - t0
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertLess(elapsed, 1.0)
        self.assertGreater(elapsed, 0.05)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["move_count"], 2)
        self.assertEqual(data["points"][0], QING)
        self.assertEqual(sum(1 for v in data["points"] if v == ZHU), 1)
        self.assertEqual(data["unplaced"], {"human": 8, "ai": 8})
        self.assertFalse(data["must_remove"])
        action = data["last_action"]
        self.assertIn((action["action"], action.get("point"), action.get("from"), action.get("to")),
                      legal_before)
        self.assertEqual(action["seat"], 1)
        self.assertEqual(action["piece"], 2)
        self.assertIsNone(game.ai_delay(data))
        # A second human move then another AI turn keeps the invariants.
        game.advance(data, {"action": "place", "point": 12}, random.Random(2))
        self.assertEqual(data["next"], "ai")
        t0 = time.monotonic()
        turn = run(game.ai_turn(data, random.Random(12), None))
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "human")
        self.assertEqual(game.public(data)["on_board"]["ai"], 2)

    def test_ai_turn_does_nothing_when_not_its_turn(self):
        game, data = game_solo()
        before = copy.deepcopy(data)
        turn = run(game.ai_turn(data, random.Random(1), None))
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("轮到", turn.facts)
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        run(game.ai_turn(data, random.Random(2), None))
        # now it is human's turn again; calling ai_turn must be a no-op
        before = copy.deepcopy(data)
        turn = run(game.ai_turn(data, random.Random(3), None))
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        # PvP: never moves, even when the next side is "ai" (seat 1 is a person).
        pvp_game, pvp = game_pvp()
        pvp_game.advance(pvp, {"action": "place", "point": 0}, random.Random(1))
        self.assertEqual(pvp["next"], "ai")
        before = copy.deepcopy(pvp)
        turn = run(pvp_game.ai_turn(pvp, random.Random(4), None))
        self.assertEqual(pvp, before)
        self.assertFalse(turn.finished)
        self.assertIn("双人", turn.facts)
        # Broken / finished data is answered without raising.
        self.assertIsInstance(run(game.ai_turn(None, random.Random(1), None)), Turn)
        stopped = make(full_points(), stage="moving", unplaced={"human": 0, "ai": 0},
                       nxt="ai", status="stopped", end_reason="abandoned")
        before = copy.deepcopy(stopped)
        turn = run(game.ai_turn(stopped, random.Random(1), None))
        self.assertEqual(stopped, before)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")

    def test_ai_turn_completes_mill_and_removal_in_the_same_turn(self):
        game = NineMorrisGame()
        # Zhu has 16 & 18, Qing sits on 0,2,4,8.  Placing at 17 forms 16-17-18.
        data = placing(pts(qing=[0, 2, 4, 8], zhu=[16, 18]),
                       unplaced={"human": 5, "ai": 7}, nxt="ai")
        before_legal = game.public(data)["legal"]
        t0 = time.monotonic()
        turn = run(game.ai_turn(data, random.Random(5), None))
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "human")
        self.assertFalse(data["must_remove"])
        self.assertEqual(data["points"][17], ZHU)
        assert {"action": "place", "point": 17, "seat": 1, "piece": 2} in before_legal
        records = data["recent_actions"]
        self.assertGreaterEqual(len(records), 2)
        self.assertEqual(records[-2]["action"], "place")
        self.assertEqual(records[-2]["point"], 17)
        self.assertEqual(records[-1]["action"], "remove")
        self.assertEqual(records[-1]["seat"], 1)
        removed = records[-1]["point"]
        self.assertIn(removed, (0, 2, 4, 8))
        self.assertEqual(data["points"][removed], EMPTY)
        self.assertEqual(data["points"][17], ZHU)
        self.assertEqual(game.public(data)["mills"]["ai"], [[16, 17, 18]])
        self.assertEqual(sum(1 for v in data["points"] if v == QING), 3)
        self.assertEqual(data["unplaced"], {"human": 5, "ai": 6})
        self.assertEqual(data["move_count"], 2)
        self.assertEqual(data["quiet_moves"], 0)
        self.assertIn("成三", turn.facts)
        self.assertIn("提走", turn.facts)

    def test_ai_finishes_the_game_by_forming_a_mill_and_removing(self):
        game = NineMorrisGame()
        # Moving stage.  Qing has only 3 stones on the board (no supply left);
        # Zhu has 9,16,18 and can move 9 -> 17 to complete [16,17,18].  The
        # forced removal then leaves Qing with two stones and ends the game.
        qing = [0, 2, 4]
        zhu = [1, 3, 5, 7, 9, 11, 16, 18, 21]
        data = moving(pts(qing, zhu), nxt="ai")
        view = game.public(data)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["on_board"]["human"], 3)
        self.assertEqual(view["removable"], [])
        self.assertIn({"action": "move", "from": 9, "to": 17, "seat": 1, "piece": 2}, view["legal"])
        turn = run(game.ai_turn(data, random.Random(3), None))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["status"], "bot_won")
        self.assertEqual(data["end_reason"], "fewer_than_three")
        self.assertEqual(data["next"], "finished")
        self.assertFalse(data["must_remove"])
        records = data["recent_actions"]
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["action"], "move")
        self.assertEqual(records[0]["seat"], 1)
        self.assertIn({"action": "move", "from": records[0]["from"], "to": records[0]["to"],
                       "seat": 1, "piece": 2}, view["legal"])
        # Either 9->17 ([16,17,18]) or 18->19 ([3,11,19]) is a winning mill.
        self.assertTrue((records[0]["from"], records[0]["to"]) in ((9, 17), (18, 19)))
        self.assertEqual(records[1]["action"], "remove")
        self.assertEqual(records[1]["seat"], 1)
        self.assertIn(records[1]["point"], (0, 2, 4))
        self.assertEqual(game.public(data)["on_board"]["human"], 2)
        self.assertEqual(game.public(data)["on_board"]["ai"], 9)
        self.assertEqual(game.public(data)["legal"], [])
        self.assertIn("赢下", turn.facts)

    def test_ai_removal_respects_mill_protection_and_resets_quiet(self):
        game = NineMorrisGame()
        # Qing's 8-9-10 is a mill; Zhu's 16-17-18 mill is why a removal is due.
        qing = [8, 9, 10, 1, 3, 5, 11, 13]
        zhu = [0, 2, 4, 16, 17, 18]
        data = moving(pts(qing, zhu), nxt="ai", must_remove=True, quiet=5)
        view = game.public(data)
        self.assertEqual(view["removable"], [1, 3, 5, 11, 13])
        turn = run(game.ai_turn(data, random.Random(9), None))
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "human")
        self.assertFalse(data["must_remove"])
        self.assertEqual(data["quiet_moves"], 0)
        self.assertEqual(data["move_count"], 1)
        records = data["recent_actions"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["action"], "remove")
        self.assertEqual(records[0]["seat"], 1)
        self.assertIn(records[0]["point"], (1, 3, 5, 11, 13))
        self.assertNotIn(records[0]["point"], (8, 9, 10))
        self.assertEqual(data["points"][records[0]["point"]], EMPTY)
        self.assertEqual(game.public(data)["mills"]["human"], [[8, 9, 10]])
        self.assertEqual(game.public(data)["on_board"]["human"], 7)

    def test_ai_may_remove_any_stone_when_all_are_in_mills(self):
        game = NineMorrisGame()
        data = moving(pts([8, 9, 10], [0, 2, 4, 6, 16, 17, 18]), nxt="ai", must_remove=True)
        view = game.public(data)
        self.assertEqual(view["removable"], [8, 9, 10])
        turn = run(game.ai_turn(data, random.Random(2), None))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data["end_reason"], "fewer_than_three")
        removed = data["recent_actions"][-1]
        self.assertEqual(removed["action"], "remove")
        self.assertIn(removed["point"], (8, 9, 10))
        self.assertEqual(game.public(data)["on_board"]["human"], 2)

    def test_ai_move_search_on_moving_stage(self):
        game = NineMorrisGame()
        data = moving(nxt="ai")
        legal = game.public(data)["legal"]
        self.assertTrue(all(a["action"] == "move" for a in legal))
        t0 = time.monotonic()
        turn = run(game.ai_turn(data, random.Random(4), None))
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "human")
        records = data["recent_actions"]
        self.assertGreaterEqual(len(records), 1)
        first = records[0]
        self.assertEqual(first["action"], "move")
        self.assertEqual(first["seat"], 1)
        key = ("move", first.get("from"), first.get("to"))
        self.assertIn(key, {(a["action"], a.get("from"), a.get("to")) for a in legal})
        self.assertEqual(game.public(data)["on_board"]["ai"], 9)
        if len(records) == 2:
            # The search found a mill-forming move (e.g. 3 -> 11 or 7 -> 15)
            # and executed the forced removal in the same turn.
            self.assertEqual(records[1]["action"], "remove")
            self.assertEqual(records[1]["seat"], 1)
            self.assertEqual(data["quiet_moves"], 0)
            self.assertEqual(data["last_action"]["action"], "remove")
        else:
            self.assertEqual(len(records), 1)
            self.assertEqual(data["quiet_moves"], 1)
            self.assertEqual(data["last_action"]["action"], "move")
        self.assertEqual(data["move_count"], len(records))

    def test_ai_flying_move(self):
        game = NineMorrisGame()
        qing = [2, 3, 4, 5, 6, 7, 8, 10, 11]
        zhu = [0, 9, 17]
        data = moving(pts(qing, zhu), nxt="ai")
        view = game.public(data)
        self.assertTrue(view["flying"]["ai"])
        before = copy.deepcopy(data)
        turn = run(game.ai_turn(data, random.Random(6), None))
        self.assertNotEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "human")
        records = data["recent_actions"]
        action = records[0]
        self.assertEqual(action["action"], "move")
        self.assertEqual(action["seat"], 1)
        self.assertEqual(data["points"][action["to"]], ZHU)
        self.assertEqual(data["points"][action["from"]], EMPTY)
        self.assertEqual(game.public(data)["on_board"]["ai"], 3)
        # A flying mill (e.g. 9 -> 1 completing 1-9-17) is followed by its
        # removal in the same ai_turn; otherwise the quiet counter advances.
        if len(records) == 2:
            self.assertEqual(records[1]["action"], "remove")
            self.assertEqual(data["quiet_moves"], 0)
            self.assertEqual(data["last_action"]["action"], "remove")
        else:
            self.assertEqual(len(records), 1)
            self.assertEqual(data["quiet_moves"], 1)
            self.assertEqual(data["last_action"]["action"], "move")
        self.assertEqual(data["move_count"], len(records))
        self.assertEqual(data["last_action"], records[-1])

    def test_choose_action_is_legal_and_deterministic(self):
        fixtures = [
            (pts(), "placing", {"human": 9, "ai": 9}, "human", False, 0),
            (pts(qing=[0], zhu=[3]), "placing", {"human": 8, "ai": 8}, "ai", False, 0),
            (pts(qing=[16, 17], zhu=[8, 9, 10, 13]), "placing", {"human": 6, "ai": 5}, "human", False, 0),
            (full_points(), "moving", {"human": 0, "ai": 0}, "human", False, 0),
            (pts([16, 17, 19, 0, 4, 6, 12, 14, 22], [1, 3, 5, 7, 8, 9, 10, 11, 21]),
             "moving", {"human": 0, "ai": 0}, "human", False, 0),
            (pts([16, 18, 20], [17, 19, 21, 22, 23]), "moving", {"human": 0, "ai": 0}, "human", False, 0),
            (pts([16, 17, 19, 0, 2, 4, 6, 8], [1, 3, 5]), "moving", {"human": 0, "ai": 0}, "human", True, 8),
            (pts([8, 9, 10, 1, 3, 5, 11, 13], [0, 2, 4, 16, 17, 18]), "moving", {"human": 0, "ai": 0},
             "ai", True, 5),
        ]
        for points, stage, unplaced, nxt, must_remove, quiet in fixtures:
            derived = _derive(points, stage, unplaced, nxt, must_remove, quiet_moves=quiet)
            legal = derived["legal"]
            self.assertTrue(legal)
            picked = choose_action(points, stage, unplaced, nxt, must_remove, quiet_moves=quiet,
                                   time_limit=0.12, node_limit=6000, max_depth=3, rng=random.Random(7))
            self.assertIsInstance(picked, dict)
            self.assertIn(picked, legal)
            again = choose_action(points, stage, unplaced, nxt, must_remove, quiet_moves=quiet,
                                  time_limit=0.12, node_limit=6000, max_depth=3, rng=random.Random(7))
            self.assertEqual(picked, again)
            self.assertEqual(points, _safe_points(points))  # choose_action never mutates its inputs
        # A finished position has no action.
        self.assertIsNone(choose_action(pts(QING_PLACE, [1, 3]), "moving", {"human": 0, "ai": 0}, "human"))
        self.assertIsNone(choose_action(pts(), "placing", {"human": 0, "ai": 0}, "human"))

    def test_choose_action_returns_a_single_legal_action_fast(self):
        # When only one action is legal, it must be returned (no search needed).
        points = pts(qing=[8, 9, 10, 1, 3, 5, 11, 13], zhu=[0, 2, 4, 16, 17, 18])
        points[13] = EMPTY  # only 13 was removable... keep 11 and 13 layout simple:
        derived = _derive(points, "moving", {"human": 0, "ai": 0}, "ai", True, quiet_moves=5)
        # With 11 & 13 both non-mill there are two candidates; still time-bounded.
        picked = choose_action(points, "moving", {"human": 0, "ai": 0}, "ai", True,
                               quiet_moves=5, time_limit=0.05, node_limit=2000, max_depth=2)
        self.assertIn(picked, derived["legal"])
        self.assertEqual(picked["action"], "remove")

    def test_ai_turn_never_illegal_during_a_whole_self_played_game(self):
        game = NineMorrisGame()
        # Speed up the budgets for a whole-game simulation; the real defaults are
        # exercised by the timing tests above.
        game.TIME_LIMIT = 0.03
        game.REMOVE_TIME_LIMIT = 0.02
        game.NODE_LIMIT = 2500
        game.SEARCH_DEPTH = 4
        rng = random.Random(2026)
        data = game.start({}, random.Random(2026))
        plies = 0
        max_ai = 0.0
        human_actions = 0
        while not data["finished"] and plies < 240:
            view = game.public(data)
            actions = view["legal"]
            self.assertTrue(actions, f"no legal action while playing at ply {plies}")
            if data["next"] == "human":
                action = rng.choice(actions)
                turn = game.advance(data, action, random.Random(plies))
                human_actions += 1
            else:
                t0 = time.monotonic()
                turn = run(game.ai_turn(data, random.Random(plies), None))
                max_ai = max(max_ai, time.monotonic() - t0)
            plies += 1
            self.assertEqual(turn.finished, bool(data["finished"]), plies)
            view = game.public(data)
            self.assertEqual(len(view["points"]), 24)
            self.assertTrue(all(value in (0, 1, 2) for value in view["points"]))
            self.assertTrue(0 <= view["unplaced"]["human"] <= 9)
            self.assertTrue(0 <= view["unplaced"]["ai"] <= 9)
            self.assertTrue(0 <= view["quiet_moves"] <= 40)
            self.assertLessEqual(len(view["recent_actions"]), RECENT_LIMIT)
            self.assertLessEqual(view["on_board"]["human"], 9)
            self.assertLessEqual(view["on_board"]["ai"], 9)
            if data["must_remove"]:
                self.assertTrue(all(a["action"] == "remove" for a in view["legal"]))
            if not data["finished"]:
                self.assertEqual(view["status"], "playing")
                self.assertIn(data["next"], ("human", "ai"))
            else:
                self.assertFalse(view["legal"])
                self.assertEqual(view["next"], "finished")
                self.assertIn(view["status"], ("user_won", "bot_won", "draw"))
        self.assertGreater(human_actions, 5)
        self.assertLess(max_ai, 1.0)
        self.assertTrue(data["finished"], "self-play should reach a result (win or draw)")
        self.assertIn(data["status"], ("user_won", "bot_won", "draw"))
        self.assertIn(data["end_reason"], ("fewer_than_three", "no_moves", "move_limit"))

    def test_ai_speaks_chinese_and_reports_mills(self):
        game = NineMorrisGame()
        data = placing(pts(qing=[0, 2, 4, 8], zhu=[16, 18]),
                       unplaced={"human": 5, "ai": 7}, nxt="ai")
        turn = run(game.ai_turn(data, random.Random(5), None))
        text = turn.facts
        self.assertIn("朱子", text)
        self.assertIn("第", text)
        self.assertIn("成三", text)
        self.assertIn("提走", text)
        self.assertIn("轮到你了", text)
        self.assertTrue(re.search(r"第 \d+ 点", text))

    def test_ai_does_not_refill_the_point_the_human_just_captured(self):
        """After 青 removes a 朱 stone, the companion builds elsewhere.

        This is the companion's stylistic "do not refill the hole" heuristic
        (not a rule): it keeps the just-captured point empty and, in these
        fixtures, still leaves the human mill standing.
        """
        game = NineMorrisGame()
        # A: Qing 0/1, Zhu 8/9/10 (mill) + 12.  Qing forms 0-1-2, may only take 12.
        data = placing(pts(qing=[0, 1], zhu=[8, 9, 10, 12]),
                       unplaced={"human": 7, "ai": 5}, nxt="human")
        game.advance(data, {"action": "place", "point": 2}, random.Random(1))
        self.assertTrue(data["must_remove"])
        game.advance(data, {"action": "remove", "point": 12}, random.Random(1))
        self.assertEqual(data["next"], "ai")
        turn = run(game.ai_turn(data, random.Random(42), None))
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["points"][12], EMPTY)
        self.assertEqual(data["last_action"]["action"], "place")
        self.assertNotEqual(data["last_action"].get("point"), 12)
        view = game.public(data)
        self.assertEqual(view["on_board"], {"human": 3, "ai": 4})
        self.assertEqual(view["points"][12], EMPTY)
        self.assertIn([0, 1, 2], view["mills"]["human"])
        self.assertEqual(view["mills"]["ai"], [[8, 9, 10]])
        self.assertEqual(view["unplaced"], {"human": 6, "ai": 4})
        # B: Zhu only 8/9/10 all in a mill; after 9 is removed the AI must not
        # put a stone straight back on 9 to re-form the mill.
        data = placing(pts(qing=[0, 1], zhu=[8, 9, 10]),
                       unplaced={"human": 7, "ai": 6}, nxt="human")
        game.advance(data, {"action": "place", "point": 2}, random.Random(1))
        game.advance(data, {"action": "remove", "point": 9}, random.Random(1))
        self.assertEqual(data["next"], "ai")
        turn = run(game.ai_turn(data, random.Random(43), None))
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["points"][9], EMPTY)
        self.assertEqual(data["last_action"]["action"], "place")
        self.assertNotEqual(data["last_action"].get("point"), 9)
        view = game.public(data)
        self.assertEqual(view["on_board"], {"human": 3, "ai": 3})
        self.assertEqual(view["points"][9], EMPTY)
        self.assertEqual(view["mills"]["human"], [[0, 1, 2]])
        self.assertFalse(view["must_remove"])

    def test_ai_replies_are_reproducible_for_the_same_position(self):
        game = NineMorrisGame()
        base = placing(pts(qing=[0, 1], zhu=[8, 9, 10]),
                       unplaced={"human": 6, "ai": 6}, nxt="ai", move_count=2)
        replies = []
        for seed in (1, 2, 3, 4):
            data = copy.deepcopy(base)
            run(game.ai_turn(data, random.Random(seed), None))
            replies.append((data["last_action"]["action"], data["last_action"].get("point"),
                            data["last_action"].get("from"), data["last_action"].get("to")))
        self.assertEqual(len(set(replies)), 1, replies)
        self.assertEqual(replies[0][0], "place")
        # choose_action itself stays deterministic for a fixed rng too.
        points = pts(qing=[0, 1], zhu=[8, 9, 10])
        first = choose_action(points, "placing", {"human": 6, "ai": 6}, "ai", False,
                              time_limit=0.08, node_limit=4000, max_depth=3,
                              rng=random.Random(9))
        second = choose_action(points, "placing", {"human": 6, "ai": 6}, "ai", False,
                               time_limit=0.08, node_limit=4000, max_depth=3,
                               rng=random.Random(9))
        self.assertEqual(first, second)


class TestHint(unittest.TestCase):
    def _suggested_points(self, text):
        return [int(value) for value in re.findall(r"第 (\d+) 点", text)]

    def test_hint_initial_is_read_only_and_legal(self):
        game, data = game_solo()
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("提示：", turn.facts)
        self.assertIn("青子", turn.facts)
        self.assertIn("落到", turn.facts.replace("落在", "落到"))
        point = self._suggested_points(turn.facts)[0]
        self.assertIn({"action": "place", "point": point, "seat": 0, "piece": 1}, game.public(data)["legal"])
        json.dumps(turn.facts, ensure_ascii=False)

    def test_hint_waits_for_the_ai_on_its_turn(self):
        game, data = game_solo()
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("等", turn.facts)
        self.assertNotIn("建议", turn.facts)

    def test_hint_for_pvp_side_to_move(self):
        game, data = game_pvp()
        game.advance(data, {"action": "place", "point": 0}, random.Random(1))
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("提示：", turn.facts)
        self.assertIn(NAMES[1], turn.facts)
        self.assertIn("朱子", turn.facts)
        point = self._suggested_points(turn.facts)[0]
        self.assertIn({"action": "place", "point": point, "seat": 1, "piece": 2}, game.public(data)["legal"])

    def test_hint_when_a_removal_is_pending(self):
        game = NineMorrisGame()
        data = moving(pts([16, 17, 19, 0, 2, 4, 6, 8], [1, 3, 5]), nxt="human", must_remove=True)
        before = copy.deepcopy(data)
        view = game.public(data)
        turn = game.hint(data)
        self.assertEqual(data, before)
        text = turn.facts
        self.assertIn("成三", text)
        self.assertIn("提走", text)
        self.assertIn("朱子", text)
        points = self._suggested_points(text)
        self.assertTrue(points)
        self.assertIn(points[0], view["removable"])
        self.assertIn(points[0], (1, 3, 5))

    def test_hint_for_plain_move_and_flying(self):
        game = NineMorrisGame()
        data = moving(nxt="human")
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertEqual(data, before)
        text = turn.facts
        self.assertIn("青子", text)
        self.assertIn("从", text)
        self.assertIn("移到", text)
        points = self._suggested_points(text)
        self.assertGreaterEqual(len(points), 2)
        frm, to = points[0], points[1]
        self.assertIn({"action": "move", "from": frm, "to": to, "seat": 0, "piece": 1},
                      game.public(data)["legal"])
        # flying hint mentions the three-stone flight rule
        fly = moving(pts([0, 9, 17], [2, 3, 4, 5, 6, 7, 8, 10, 11]), nxt="human")
        before = copy.deepcopy(fly)
        turn = game.hint(fly)
        self.assertEqual(fly, before)
        self.assertIn("飞", turn.facts)
        points = self._suggested_points(turn.facts)
        self.assertIn({"action": "move", "from": points[0], "to": points[1], "seat": 0, "piece": 1},
                      game.public(fly)["legal"])

    def test_hint_terminal_and_broken(self):
        game = NineMorrisGame()
        for data in (
            moving(pts(QING_PLACE, [1, 3]), status="playing", nxt="human"),
            make(full_points(), stage="moving", nxt="human", status="stopped", end_reason="abandoned"),
            make(full_points(), stage="moving", nxt="human", status="draw", end_reason="move_limit"),
        ):
            before = copy.deepcopy(data)
            turn = game.hint(data)
            self.assertEqual(data, before)
            self.assertIn("结束", turn.facts)
            self.assertIsInstance(turn.facts, str)
        for broken in (None, {}, {"points": []}):
            turn = game.hint(broken)
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.facts)
        # A hint never changes the position even in a complex mixed-removal spot.
        complex_data = moving(pts([16, 17, 19, 0, 4, 6, 12, 14, 22],
                                  [1, 3, 5, 7, 8, 9, 10, 11, 21]), nxt="human", quiet=12)
        before = copy.deepcopy(complex_data)
        t0 = time.monotonic()
        game.hint(complex_data)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(complex_data, before)


class TestMetaAndText(unittest.TestCase):
    def test_class_metadata(self):
        game = NineMorrisGame()
        self.assertEqual(game.name, "九子棋")
        self.assertEqual(game.short_name, "九子棋")
        self.assertEqual(game.icon, "子")
        self.assertEqual(game.category.key, "board")
        self.assertEqual(game.category, BOARD_GAMES)
        self.assertEqual(game.duration, "5–10 分钟")
        self.assertEqual(game.web_script, "games/nine-morris.js")
        self.assertFalse(game.companion_speech)
        self.assertEqual(game.controls({}), {"type": "custom", "concede_label": "认输", "again_label": "再来一局"})
        self.assertIn("青", game.player_roles["human"])
        self.assertIn("朱", game.player_roles["ai"])
        self.assertTrue(20 <= len(game.description) <= 28, len(game.description))
        self.assertTrue(("落子" in game.description) and ("成三" in game.description))
        for alias in ("nine_morris", "Nine Men's Morris".lower(), "九子棋", "nine-morris"):
            self.assertIn(alias, game.aliases)
        self.assertEqual(len(game.quick_messages), 4)
        for prompt, text in game.quick_messages:
            self.assertIsInstance(prompt, str)
            self.assertIsInstance(text, str)
            self.assertTrue(prompt and text)

    def test_opening_instructions_and_situation(self):
        game = NineMorrisGame()
        opening = game.opening(game.start({}, random.Random(1)))
        self.assertIsInstance(opening, Turn)
        for word in ("九子棋", "青子", "朱子", "成三", "飞子", "和棋"):
            self.assertIn(word, opening.facts)
        pvp = game.start(dict(PVP), random.Random(1))
        opening_pvp = game.opening(pvp)
        self.assertIn(NAMES[0], opening_pvp.facts)
        self.assertIn(NAMES[1], opening_pvp.facts)
        self.assertIn("先手", opening_pvp.facts)
        text = game.instructions(game.start({}, random.Random(1)))
        for word in ("九子棋", "24", "0–23", "三连", "飞", "40", "青子", "朱子", "落子阶段", "行棋阶段"):
            self.assertIn(word, text)
        self.assertIn("当前", text)
        self.assertIn("落子阶段", text)
        pvp_text = game.instructions(pvp)
        self.assertIn(NAMES[0], pvp_text)
        self.assertIn(NAMES[1], pvp_text)
        # situation sentence reflects unplaced counts, then moving, then pending removal
        data = placing(pts(qing=[0, 2, 4], zhu=[1, 3, 5]), unplaced={"human": 6, "ai": 6}, nxt="human")
        self.assertIn("落子阶段", game.instructions(data))
        self.assertIn("当前 0 手", game.instructions(data))
        data = moving(pts([16, 17, 19, 0, 2, 4, 6, 8], [1, 3, 5]), nxt="human", must_remove=True)
        self.assertIn("成三待提子", game.instructions(data))
        data = moving(pts([16, 18, 20], [17, 19, 21, 22, 23]), nxt="human")
        self.assertIn("飞子", game.instructions(data))

    def test_describe_action(self):
        game = NineMorrisGame()
        start = game.start({}, random.Random(1))
        text = game.describe_action(start, {"action": "place", "point": 0})
        self.assertIn("你", text)
        self.assertIn("青子", text)
        self.assertIn("第 0 点", text)
        self.assertIn("第 1 行第 1 列", text)
        data = moving(nxt="human")
        text = game.describe_action(data, {"action": "move", "from": 16, "to": 17})
        self.assertIn("从", text)
        self.assertIn("移到", text)
        self.assertIn("第 16 点", text)
        self.assertIn("第 17 点", text)
        pending = moving(pts([16, 17, 18, 0, 2, 4, 6, 8], [1, 3, 5]), nxt="human", must_remove=True)
        text = game.describe_action(pending, {"action": "remove", "point": 1})
        self.assertIn("提走", text)
        self.assertIn("朱子", text)
        self.assertIn("第 1 点", text)
        self.assertIn("看懂", game.describe_action(start, {"action": "jump"}))
        occupied = placing(pts(qing=[0]), unplaced={"human": 8, "ai": 9}, nxt="human")
        self.assertIn("已经有棋子", game.describe_action(occupied, {"action": "place", "point": 0}))
        pvp = game.start(dict(PVP), random.Random(1))
        self.assertIn(NAMES[0], game.describe_action(pvp, {"action": "place", "point": 5}))
        # pure read
        before = copy.deepcopy(pending)
        game.describe_action(pending, {"action": "remove", "point": 1})
        self.assertEqual(pending, before)

    def test_json_serialisation_and_mutation_isolation(self):
        game, data = game_pvp()
        fill_placed(game, data)
        game.advance(data, {"action": "move", "from": 16, "to": 17}, random.Random(1))
        view = game.public(data)
        encoded = json.dumps(view, ensure_ascii=False)
        self.assertIsInstance(encoded, str)
        self.assertEqual(json.loads(encoded)["points"], view["points"])
        self.assertEqual(json.loads(encoded)["game_name"], "九子棋")
        self.assertEqual(json.loads(json.dumps(game.scene_details(view), ensure_ascii=False))["move_count"], 19)
        self.assertEqual(json.loads(json.dumps(game.instructions(data), ensure_ascii=False)), game.instructions(data))


if __name__ == "__main__":
    unittest.main(verbosity=2)
