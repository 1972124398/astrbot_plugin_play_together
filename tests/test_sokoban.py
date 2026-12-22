"""Rules, solvability, hints, public projection and copy for the Sokoban game.

Every level is checked by an .x independent push-state A* solver defined in this
file (it never calls the hint solver inside sokoban.py); the solver's move
sequence is then replayed through the real ``SokobanGame.advance`` API until the
whole seven-level run ends with ``puzzle_win``.
"""

import copy
import heapq
import itertools
import json
import sys
import unittest
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.game_api import PUZZLE_GAMES, Game, Turn
from astrbot_plugin_play_together.sokoban import (
    LEVEL_NAMES,
    LEVELS,
    MAX_HISTORY,
    PUBLIC_KEYS,
    SokobanGame,
    TOTAL_LEVELS,
    parse_move,
)

EXPECTED_PUBLIC_KEYS = {
    "rows", "cols", "level", "total_levels", "level_name",
    "walls", "floor", "targets", "boxes", "player",
    "moves", "pushes", "total_moves", "total_pushes",
    "undo_available", "level_complete", "status", "goal_count", "boxes_on_goal",
    "levels_cleared", "hint", "last_move",
}
EVENT_KEYS = {"seq", "type", "direction", "pushed", "reason", "from", "to", "level"}
HINT_KEYS = {"direction", "kind"}

# Shortest pushes proven by the independent A* solver below (see
# SolvabilityTests).  They grow strictly from level to level.
EXPECTED_MIN_PUSHES = (1, 2, 3, 5, 8, 10, 15)
# Exact shortest moves for the small levels (plain step BFS) and for the first
# five levels (offline Dijkstra); the last two are only checked for solvability.
EXPECTED_MIN_MOVES = {0: 1, 1: 3, 2: 10, 3: 15, 4: 19}

DELTAS = {"up": (-1, 0), "down": (1, 0), "left": (0, -1), "right": (0, 1)}
DIRECTION_ORDER = ("up", "left", "down", "right")


# ---------------------------------------------------------------------------
# Independent oracle: step BFS for minimal moves, push A* for minimal pushes
# ---------------------------------------------------------------------------
def read_map(rows):
    """Independent map reader for the oracle; does not import sokoban helpers."""
    rows = tuple(rows)
    cols = len(rows[0])
    walls, targets, boxes, players = set(), set(), set(), []
    for r, line in enumerate(rows):
        for c, ch in enumerate(line):
            cell = (r, c)
            if ch == "#":
                walls.add(cell)
            elif ch == ".":
                targets.add(cell)
            elif ch == "$":
                boxes.add(cell)
            elif ch == "*":
                boxes.add(cell)
                targets.add(cell)
            elif ch == "@":
                players.append(cell)
            elif ch == "+":
                players.append(cell)
                targets.add(cell)
            elif ch not in ("-", " "):
                raise AssertionError(f"unexpected glyph {ch!r}")
    if len(players) != 1 or not boxes or len(boxes) != len(targets):
        raise AssertionError("malformed oracle level")
    return {"rows": len(rows), "cols": cols, "walls": frozenset(walls),
            "targets": frozenset(targets), "boxes": frozenset(boxes), "player": players[0]}


def step_bfs_min_moves(rows, limit=400_000):
    """Plain BFS over full step states (player + boxes); returns minimal moves."""
    board = read_map(rows)
    cols = board["cols"]
    walls, targets = board["walls"], board["targets"]
    start_boxes = tuple(sorted(boxes_to_ints(board["boxes"], cols)))
    start = (board["player"][0] * cols + board["player"][1], start_boxes)
    seen = {start}
    queue = deque([(start, 0)])
    while queue:
        (player, boxes), depth = queue.popleft()
        if set(boxes) <= {t[0] * cols + t[1] for t in targets}:
            return depth
        if len(seen) > limit:
            return None
        pr, pc = divmod(player, cols)
        for name in DIRECTION_ORDER:
            dr, dc = DELTAS[name]
            nr, nc = pr + dr, pc + dc
            nxt = nr * cols + nc
            if not (0 <= nr < board["rows"] and 0 <= nc < cols) or (nr, nc) in walls:
                continue
            box_list = list(boxes)
            if nxt in boxes:
                br, bc = nr + dr, nc + dc
                dest = br * cols + bc
                if not (0 <= br < board["rows"] and 0 <= bc < cols) or (br, bc) in walls or dest in boxes:
                    continue
                box_list[box_list.index(nxt)] = dest
                box_list.sort()
            state = (nxt, tuple(box_list))
            if state in seen:
                continue
            seen.add(state)
            queue.append((state, depth + 1))
    return None


def boxes_to_ints(cells, cols):
    return {r * cols + c for r, c in cells}


class IndependentSolver:
    """Push-state A* written only for the tests.

    State: (frozenset of box cell indices, smallest cell of the player's
    reachable region).  Heuristic: minimum-cost box-to-target assignment using
    walls-only reverse-push distances.  A goal is returned only after it is
    popped from the heap, so the reported push count is minimal.  Sound
    deadlock pruning only drops states that provably cannot be solved.
    """

    def __init__(self, rows):
        board = read_map(rows)
        self.rows, self.cols = board["rows"], board["cols"]
        self.walls = boxes_to_ints(board["walls"], self.cols)
        self.targets = frozenset(boxes_to_ints(board["targets"], self.cols))
        self.boxes = frozenset(boxes_to_ints(board["boxes"], self.cols))
        self.player = board["player"][0] * self.cols + board["player"][1]
        self._neighbors = {}
        for cell in range(self.rows * self.cols):
            if cell in self.walls:
                continue
            r, c = divmod(cell, self.cols)
            moves = []
            for name in DIRECTION_ORDER:
                dr, dc = DELTAS[name]
                nr, nc = r + dr, c + dc
                if 0 <= nr < self.rows and 0 <= nc < self.cols and nr * self.cols + nc not in self.walls:
                    moves.append((name, nr * self.cols + nc))
            self._neighbors[cell] = tuple(moves)
        self._per_target = [self._reverse_distances(t) for t in sorted(self.targets)]
        self._nearest = {}
        for table in self._per_target:
            for cell, distance in table.items():
                if cell not in self._nearest or distance < self._nearest[cell]:
                    self._nearest[cell] = distance

    def _reverse_distances(self, target):
        """Shortest pushes for a lone box on each cell to reach *target*."""
        dist = {target: 0}
        queue = deque([target])
        cols = self.cols
        while queue:
            cell = queue.popleft()
            r, c = divmod(cell, cols)
            for name in DIRECTION_ORDER:
                dr, dc = DELTAS[name]
                pr, pc = r - dr, c - dc
                br, bc = r - 2 * dr, c - 2 * dc
                if not (0 <= pr < self.rows and 0 <= pc < cols and 0 <= br < self.rows and 0 <= bc < cols):
                    continue
                prev_cell, behind = pr * cols + pc, br * cols + bc
                if prev_cell in self.walls or behind in self.walls or prev_cell in dist:
                    continue
                dist[prev_cell] = dist[cell] + 1
                queue.append(prev_cell)
        return dist

    def region(self, start, boxes):
        """BFS over free cells: cell -> (distance, previous cell, direction)."""
        seen = {start: (0, None, None)}
        queue = deque([start])
        while queue:
            cur = queue.popleft()
            for name, nxt in self._neighbors[cur]:
                if nxt in boxes or nxt in seen:
                    continue
                seen[nxt] = (seen[cur][0] + 1, cur, name)
                queue.append(nxt)
        return seen

    def heuristic(self, boxes):
        best = 10 ** 9
        for perm in itertools.permutations(range(len(self._per_target)), len(boxes)):
            total = 0
            for index, box in enumerate(sorted(boxes)):
                total += self._per_target[perm[index]].get(box, 999)
                if total >= best:
                    break
            best = min(best, total)
        return best

    def dead(self, boxes):
        for box in boxes:
            if box not in self.targets and box not in self._nearest:
                return True
        cols, walls = self.cols, self.walls
        for box in boxes:
            if box in self.targets:
                continue
            r, c = divmod(box, cols)
            for dr, dc in ((0, 0), (0, -1), (-1, 0), (-1, -1)):
                r0, c0 = r + dr, c + dc
                if r0 < 0 or c0 < 0 or r0 + 1 >= self.rows or c0 + 1 >= cols:
                    continue
                square = {r0 * cols + c0, r0 * cols + c0 + 1,
                          (r0 + 1) * cols + c0, (r0 + 1) * cols + c0 + 1}
                if square <= (walls | boxes):
                    return True
        return False

    def _path(self, region, start, end):
        steps = []
        cell = end
        while cell != start:
            _, prev, name = region[cell]
            steps.append(name)
            cell = prev
        steps.reverse()
        return steps

    def solve(self, boxes=None, player=None, limit=200_000):
        """Return ``(min_pushes, full_move_list)`` or ``None`` if unsolvable."""
        cols = self.cols
        boxes = self.boxes if boxes is None else frozenset(boxes_to_ints(boxes, cols))
        player = self.player if player is None else player[0] * cols + player[1]
        if boxes <= self.targets:
            return 0, []
        start = (boxes, min(self.region(player, boxes)))
        best = {start: 0}
        parent = {}
        tie = 0
        heap = [(self.heuristic(boxes), 0, tie, start)]
        expanded = 0
        while heap:
            _, cost, _, state = heapq.heappop(heap)
            if best.get(state, 10 ** 9) < cost:
                continue
            boxes_now, anchor = state
            if boxes_now <= self.targets:
                chain = []
                cur = state
                while cur != start:
                    prev_state, edge = parent[cur]
                    chain.append(edge)
                    cur = prev_state
                chain.reverse()
                steps = []
                cur_boxes = boxes
                cur_player = player
                for push in chain:
                    region = self.region(cur_player, cur_boxes)
                    steps.extend(self._path(region, cur_player, push["behind"]))
                    steps.append(push["direction"])
                    dr, dc = DELTAS[push["direction"]]
                    cur_player = push["box"]
                    cur_boxes = frozenset((cur_boxes - {push["box"]}) | {push["box"] + dr * cols + dc})
                return len(chain), steps
            expanded += 1
            if expanded > limit:
                return None
            region = self.region(anchor, boxes_now)
            for box in sorted(boxes_now):
                br, bc = divmod(box, cols)
                for name in DIRECTION_ORDER:
                    dr, dc = DELTAS[name]
                    nr, nc = br + dr, bc + dc
                    if not (0 <= nr < self.rows and 0 <= nc < cols):
                        continue
                    dest = nr * cols + nc
                    if dest in self.walls or dest in boxes_now:
                        continue
                    behind = (br - dr) * cols + (bc - dc)
                    if behind not in region:
                        continue
                    next_boxes = frozenset((boxes_now - {box}) | {dest})
                    if self.dead(next_boxes):
                        continue
                    next_state = (next_boxes, min(self.region(box, next_boxes)))
                    next_cost = cost + 1
                    if next_cost >= best.get(next_state, 10 ** 9):
                        continue
                    best[next_state] = next_cost
                    parent[next_state] = (state, {"box": box, "direction": name, "behind": behind})
                    tie += 1
                    heapq.heappush(heap, (next_cost + self.heuristic(next_boxes),
                                          next_cost, tie, next_state))
        return None


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------
class ExplodingRng:
    """Any mention of randomness must fail: Sokoban is fully deterministic."""

    def __init__(self):
        self.calls = 0

    def __getattr__(self, name):
        self.calls += 1
        raise AssertionError(f"rng must not be used (tried .{name})")


class FixedRng:
    """rng that records calls; only used to prove nothing is consumed."""

    def __init__(self):
        self.calls = 0

    def random(self):
        self.calls += 1
        return 0.5

    def randint(self, *args, **kwargs):
        self.calls += 1
        return 1

    def choice(self, values):
        self.calls += 1
        return values[0]

    def sample(self, *args, **kwargs):
        self.calls += 1
        return []


def play_sequence(game, data, directions, rng=None):
    """Apply directions through advance; returns the list of turns."""
    rng = rng or ExplodingRng()
    turns = []
    for direction in directions:
        turns.append(game.advance(data, direction, rng))
    return turns


def solve_level(index, boxes=None, player=None):
    return IndependentSolver(LEVELS[index]).solve(boxes=boxes, player=player)


def roundtrip(data):
    """Deep JSON copy: proves the private state stays serialisable and detached."""
    return json.loads(json.dumps(data, ensure_ascii=False))


class SokobanTestCase(unittest.TestCase):
    def setUp(self):
        self.game = SokobanGame()
        self.rng = ExplodingRng()
        self.data = self.game.start({}, self.rng)

    # --------------------------------------------------------------- helpers
    def fresh(self):
        return self.game.start({}, ExplodingRng())

    def reach_level(self, target, data=None):
        """Play solver solutions for earlier levels until *target* (0-based)."""
        data = self.fresh() if data is None else data
        for index in range(target):
            result = solve_level(index)
            self.assertIsNotNone(result)
            _, steps = result
            play_sequence(self.game, data, steps)
            self.assertEqual(data["status"], "level_complete")
            self.game.advance(data, {"action": "next"}, self.rng)
        self.assertEqual(data["level"], target)
        self.assertEqual(data["status"], "playing")
        return data

    def public(self, data=None):
        return self.game.public(self.data if data is None else data)

    def assert_unchanged(self, before, after, allowed=()):
        """Compare whole private state, allowing only explicitly listed top keys."""
        self.assertEqual(set(before), set(after))
        for key in before:
            if key in allowed:
                continue
            self.assertEqual(before[key], after[key], f"unexpected change in {key!r}")


# ---------------------------------------------------------------------------
# Contract and catalogue
# ---------------------------------------------------------------------------
class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.game = SokobanGame()

    def test_class_contract(self):
        game = self.game
        self.assertIsInstance(game, Game)
        self.assertIs(game.category, PUZZLE_GAMES)
        self.assertEqual(game.category.key, "puzzle")
        self.assertEqual(game.name, "推箱子")
        for alias in ("sokoban", "推箱子", "仓库番", "推箱"):
            self.assertIn(alias, game.aliases)
        self.assertEqual(game.web_script, "games/sokoban.js")
        self.assertEqual(len(game.icon), 1)
        self.assertFalse(game.icon.isspace())
        self.assertTrue(game.duration)
        self.assertIn("分钟", game.duration)
        self.assertTrue(game.player_roles.get("human"))
        self.assertTrue(game.player_roles.get("ai"))
        self.assertIn("七", game.description)
        self.assertIn("木箱", game.description)

    def test_controls_are_custom_with_required_labels(self):
        self.assertEqual(
            self.game.controls({}),
            {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"},
        )

    def test_quick_messages_are_usable_pairs(self):
        messages = self.game.quick_messages
        self.assertGreaterEqual(len(messages), 3)
        for pair in messages:
            self.assertEqual(len(pair), 2)
            label, text = pair
            self.assertIsInstance(label, str)
            self.assertIsInstance(text, str)
            self.assertTrue(label.strip())
            self.assertTrue(text.strip())
            self.assertLessEqual(len(label), 16)
            self.assertLessEqual(len(text), 80)

    def test_opening_is_generated_and_teaches_the_game(self):
        turn = self.game.opening(self.game.start({}, ExplodingRng()))
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        for keyword in ("推箱子", "7 关", "第 1 关", "木箱", "方向键", "WASD", "提示", "撤销", "重置", "下一关"):
            self.assertIn(keyword, turn.facts)

    def test_instructions_cover_rules_protocol_and_outcomes(self):
        text = self.game.instructions({})
        for keyword in (
            "7 关", "7×7", "10×10", "目标", "木箱", "墙", "推不动", "level_complete",
            "puzzle_win", "stopped", "undo", "reset", "next", "direction", "hint",
            "up", "down", "left", "right", "WASD", "ArrowUp", "100 步", "public",
            "total_levels", "boxes_on_goal", "undo_available", "level_complete",
        ):
            self.assertIn(keyword, text)

    def test_public_keys_constant_matches_allowlist(self):
        self.assertEqual(set(PUBLIC_KEYS), EXPECTED_PUBLIC_KEYS)


class LevelCatalogTests(unittest.TestCase):
    def test_catalog_shape_and_progression(self):
        self.assertEqual(TOTAL_LEVELS, len(LEVELS))
        self.assertGreaterEqual(TOTAL_LEVELS, 6)
        self.assertLessEqual(TOTAL_LEVELS, 8)
        self.assertEqual(len(LEVEL_NAMES), TOTAL_LEVELS)
        self.assertEqual(len(set(LEVEL_NAMES)), TOTAL_LEVELS)
        for index, name in enumerate(LEVEL_NAMES):
            self.assertTrue(name.startswith("第"))
            self.assertIn("关", name)
            self.assertIn(" · ", name)
        box_counts = []
        sizes = []
        for rows in LEVELS:
            width = len(rows[0])
            height = len(rows)
            self.assertTrue(all(len(row) == width for row in rows), "rows must be rectangular")
            self.assertTrue(7 <= height <= 10 and 7 <= width <= 10, (height, width))
            self.assertTrue(all(row[0] == "#" and row[-1] == "#" for row in rows))
            self.assertEqual(rows[0], "#" * width)
            self.assertEqual(rows[-1], "#" * width)
            floor = [(r, c) for r, row in enumerate(rows) for c, ch in enumerate(row) if ch != "#"]
            boxes, targets, players = [], [], []
            for r, c in floor:
                ch = rows[r][c]
                if ch in "$*":
                    boxes.append((r, c))
                if ch in ".*+":
                    targets.append((r, c))
                if ch in "@+":
                    players.append((r, c))
            self.assertEqual(len(players), 1)
            self.assertGreaterEqual(len(boxes), 1)
            self.assertLessEqual(len(boxes), 4)
            self.assertEqual(len(boxes), len(targets))
            self.assertTrue(set(boxes) <= set(floor) and set(targets) <= set(floor))
            box_counts.append(len(boxes))
            sizes.append((height, width))
        self.assertEqual(box_counts[0], 1)
        self.assertGreaterEqual(box_counts[-1], 3)
        self.assertGreaterEqual(sizes[-1][0] * sizes[-1][1], sizes[0][0] * sizes[0][1])
        self.assertEqual(box_counts, [1, 2, 2, 4, 3, 4, 4])
        # The last two maps are the biggest / most involved ones.
        self.assertGreaterEqual(sizes[5][1], 10)
        self.assertEqual(sizes[6], (9, 9))

    def test_start_creates_first_level_state_and_is_json_serialisable(self):
        game = SokobanGame()
        rng = ExplodingRng()
        data = game.start({}, rng)
        self.assertEqual(data["level"], 0)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["pushes"], 0)
        self.assertEqual(data["history"], [])
        self.assertEqual(data["hint"], None)
        self.assertEqual(rng.calls, 0)
        json.dumps(data, ensure_ascii=False)
        view = game.public(data)
        self.assertEqual(view["level"], 1)
        self.assertEqual(view["total_levels"], TOTAL_LEVELS)
        self.assertEqual(view["level_name"], LEVEL_NAMES[0])
        self.assertEqual(view["rows"], 7)
        self.assertEqual(view["cols"], 7)
        self.assertEqual(view["goal_count"], 1)
        self.assertEqual(view["boxes_on_goal"], 0)
        self.assertFalse(view["undo_available"])
        self.assertFalse(view["level_complete"])

    def test_levels_are_original_and_do_not_repeat(self):
        # No two maps are identical or simple rotations; names are unique.
        normalized = ["\n".join(rows) for rows in LEVELS]
        self.assertEqual(len(set(normalized)), TOTAL_LEVELS)
        for rows in LEVELS:
            self.assertNotIn("http", "\n".join(rows))


# ---------------------------------------------------------------------------
# Independent solvability proofs
# ---------------------------------------------------------------------------
class SolvabilityTests(unittest.TestCase):
    def setUp(self):
        self.game = SokobanGame()
        self.rng = ExplodingRng()

    def test_every_level_is_solved_by_the_independent_solver_and_replayed(self):
        data = self.game.start({}, self.rng)
        previous_pushes = 0
        total_steps = 0
        for index, rows in enumerate(LEVELS):
            with self.subTest(level=index + 1):
                solver = IndependentSolver(rows)
                result = solver.solve()
                self.assertIsNotNone(result, f"level {index + 1} is not solvable")
                pushes, steps = result
                self.assertEqual(pushes, EXPECTED_MIN_PUSHES[index])
                self.assertGreater(pushes, previous_pushes)
                previous_pushes = pushes
                self.assertEqual(data["level"], index)
                self.assertEqual(data["status"], "playing")
                turns = play_sequence(self.game, data, steps, self.rng)
                total_steps += len(steps)
                self.assertTrue(all(isinstance(turn, Turn) and turn.generated for turn in turns))
                self.assertEqual(data["moves"], len(steps))
                self.assertEqual(data["pushes"], pushes)
                self.assertEqual(data["total_moves"], total_steps)
                self.assertEqual(data["levels_cleared"], index + 1)
                view = self.game.public(data)
                self.assertTrue(view["level_complete"])
                self.assertEqual(view["boxes_on_goal"], view["goal_count"])
                self.assertEqual(view["boxes_on_goal"], sum(row.count("$") + row.count("*") for row in rows))
                if index == TOTAL_LEVELS - 1:
                    self.assertEqual(data["status"], "won")
                    self.assertTrue(turns[-1].finished)
                    self.assertEqual(turns[-1].outcome, "puzzle_win")
                else:
                    self.assertEqual(data["status"], "level_complete")
                    self.assertFalse(turns[-1].finished)
                    self.assertEqual(turns[-1].outcome, "")
                    nxt = self.game.advance(data, {"action": "next"}, self.rng)
                    self.assertFalse(nxt.finished)
                    self.assertEqual(data["level"], index + 1)
                    self.assertEqual(data["moves"], 0)
                    self.assertEqual(data["pushes"], 0)
                    self.assertEqual(data["history"], [])
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["levels_cleared"], TOTAL_LEVELS)
        json.dumps(data, ensure_ascii=False)

    def test_small_levels_match_plain_step_bfs_minimum_moves(self):
        for index, expected in ((0, 1), (1, 3), (2, 10)):
            with self.subTest(level=index + 1):
                self.assertEqual(step_bfs_min_moves(LEVELS[index]), expected)

    def test_solver_understands_box_into_corner_deadlocks(self):
        # A crafted single-box map with its target on the bottom row: the box
        # can be pushed down and left onto it, but a box parked in the top-left
        # corner can never reach the target again.
        rows = (
            "######",
            "#----#",
            "#----#",
            "#-$--#",
            "#-@--#",
            "#.---#",
            "######",
        )
        solver = IndependentSolver(rows)
        good = solver.solve()
        self.assertIsNotNone(good)
        dead = solver.solve(boxes={(1, 1)}, player=(2, 2))
        self.assertIsNone(dead)

    def test_the_very_last_move_of_each_solution_flips_the_level_complete(self):
        # Reach every level through the real next flow, replay the oracle's
        # solution up to its final step and check that only that last step
        # completes the level (or wins on the final level).
        for index in range(TOTAL_LEVELS):
            with self.subTest(level=index + 1):
                result = solve_level(index)
                self.assertIsNotNone(result)
                pushes, steps = result
                data = self.game.start({}, ExplodingRng())
                for earlier in range(index):
                    _, earlier_steps = solve_level(earlier)
                    play_sequence(self.game, data, earlier_steps)
                    self.game.advance(data, {"action": "next"}, ExplodingRng())
                self.assertEqual(data["level"], index)
                before_last = copy.deepcopy(data)
                last_dir = steps[-1]
                prefix = steps[:-1]
                play_sequence(self.game, data, prefix)
                if prefix:
                    view = self.game.public(data)
                    self.assertFalse(view["level_complete"])
                    self.assertEqual(data["status"], "playing")
                before_boxes = {tuple(cell) for cell in data["boxes"]}
                turn = self.game.advance(data, last_dir, ExplodingRng())
                self.assertEqual(data["pushes"], pushes)
                self.assertEqual(data["moves"], len(steps))
                self.assertNotEqual(before_boxes, {tuple(cell) for cell in data["boxes"]})
                self.assertNotEqual(before_last["boxes"], data["boxes"])
                if index < TOTAL_LEVELS - 1:
                    self.assertEqual(data["status"], "level_complete")
                    self.assertFalse(turn.finished)
                else:
                    self.assertEqual(data["status"], "won")
                    self.assertTrue(turn.finished)
                    self.assertEqual(turn.outcome, "puzzle_win")


# ---------------------------------------------------------------------------
# Input parsing
# ---------------------------------------------------------------------------
class ParseMoveTests(unittest.TestCase):
    def test_accepts_whitelisted_shapes(self):
        cases = [
            ("up", ("direction", "up")), ("UP", ("direction", "up")),
            ("  Up  ", ("direction", "up")), ("w", ("direction", "up")),
            ("W", ("direction", "up")), ("u", ("direction", "up")),
            ("arrowup", ("direction", "up")), ("ArrowUp", ("direction", "up")),
            ("↑", ("direction", "up")), ("上", ("direction", "up")),
            ("down", ("direction", "down")), ("s", ("direction", "down")),
            ("S", ("direction", "down")), ("arrowdown", ("direction", "down")),
            ("↓", ("direction", "down")), ("下", ("direction", "down")),
            ("left", ("direction", "left")), ("a", ("direction", "left")),
            ("l", ("direction", "left")), ("ArrowLeft", ("direction", "left")),
            ("←", ("direction", "left")), ("左", ("direction", "left")),
            ("right", ("direction", "right")), ("d", ("direction", "right")),
            ("D", ("direction", "right")), ("r", ("direction", "right")),
            ("arrowright", ("direction", "right")), ("→", ("direction", "right")),
            ("右", ("direction", "right")),
            ("undo", ("action", "undo")), ("UNDO", ("action", "undo")),
            ("reset", ("action", "reset")), ("next", ("action", "next")),
            ("撤销", ("action", "undo")), ("重置", ("action", "reset")),
            ("下一关", ("action", "next")),
            ('{"direction":"up"}', ("direction", "up")),
            ('  {"direction": "DOWN"}  ', ("direction", "down")),
            ('{"direction":"W"}', ("direction", "up")),
            ('{"direction":"arrowleft"}', ("direction", "left")),
            ('{"direction":"←"}', ("direction", "left")),
            ('{"action":"up"}', ("direction", "up")),
            ('{"action":"left"}', ("direction", "left")),
            ('{"action":"undo"}', ("action", "undo")),
            ('{"action":"reset"}', ("action", "reset")),
            ('{"action":"next"}', ("action", "next")),
            ('{"action":"撤销"}', ("action", "undo")),
            ({"direction": "up"}, ("direction", "up")),
            ({"direction": "right"}, ("direction", "right")),
            ({"action": "up"}, ("direction", "up")),
            ({"action": "undo"}, ("action", "undo")),
            ({"action": "reset"}, ("action", "reset")),
            ({"action": "next"}, ("action", "next")),
            ("w", ("direction", "up")), ("s", ("direction", "down")),
            ("a", ("direction", "left")), ("d", ("direction", "right")),
        ]
        for value, expected in cases:
            with self.subTest(value=repr(value)):
                self.assertEqual(parse_move(value), expected)

    def test_rejects_everything_else(self):
        bad = (
            "", "   ", "\n\t", "abc", "north", "up up", "up,down", "move up",
            "null", "true", "false", "0", "3.5", "[]", "[1, 2]", "{}",
            '{"direction":"up"} trailing', '{"direction":"up",}',
            '{"direction":"up"', '{"direction": "north"}', '{"direction": ""}',
            '{"direction": 1}', '{"direction": null}', '{"direction": true}',
            '{"direction": ["up"]}', '{"direction": {"v": "up"}}',
            '{"direction": "up", "extra": 1}', '{"direction": "up", "action": "undo"}',
            '{"action": "undo", "direction": "up"}', '{"action": "undo", "extra": 1}',
            '{"action": "jump"}', '{"action": "move"}', '{"action": ""}',
            '{"action": 1}', '{"action": null}', '{"action": ["undo"]}',
            '{"action": true}', '{"Direction": "up"}', '{"Action": "undo"}',
            '{"foo": "up"}',
            '{"up": true}', '{"undo": true}', '{"next": 1}',
            '{"action": "undo"} {}', '{"direction":"up"}{"action":"undo"}',
            '{"direction": ' + "[" * 60 + "]" * 60 + "}",
            "[" * 900 + "]" * 900, "up" + " " * 300 + "x", "u" * 500,
            "UP" * 100,
            None, True, False, 0, 1, 40, 3.5, [], ["up"], [{"direction": "up"}],
            (), ("up",), set(), {"up"}, b"up", b'{"direction":"up"}',
            object(), lambda: "up",
            {}, {"direction": None}, {"direction": ""}, {"direction": 3},
            {"direction": True}, {"direction": ["up"]}, {"direction": {"v": "up"}},
            {"direction": "up", "extra": 1}, {"direction": "up", "action": "undo"},
            {"action": "undo", "direction": "up"}, {"action": "undo", "extra": 1},
            {"action": "jump"}, {"action": ["undo"]}, {"action": None},
            {"foo": "up"}, {"Direction": "up"}, {"action": "next", "x": 1},
        )
        for value in bad:
            with self.subTest(value=repr(value)):
                self.assertIsNone(parse_move(value))


# ---------------------------------------------------------------------------
# Movement, pushing and the movement history
# ---------------------------------------------------------------------------
class MovementTests(SokobanTestCase):
    def test_first_level_single_push_clears_the_level(self):
        data = self.data
        turn = self.game.advance(data, {"direction": "up"}, self.rng)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(data["player"], [3, 3])
        self.assertEqual(data["boxes"], [[2, 3]])
        self.assertEqual(data["moves"], 1)
        self.assertEqual(data["pushes"], 1)
        self.assertEqual(data["total_moves"], 1)
        self.assertEqual(data["total_pushes"], 1)
        self.assertEqual(data["status"], "level_complete")
        view = self.game.public(data)
        self.assertEqual(view["boxes_on_goal"], 1)
        self.assertTrue(view["level_complete"])
        self.assertEqual(view["goal_count"], 1)
        self.assertEqual(view["status"], "level_complete")
        self.assertFalse(view["undo_available"])
        self.assertEqual(view["last_move"]["type"], "level_clear")
        self.assertEqual(view["last_move"]["direction"], "up")
        self.assertEqual(view["last_move"]["from"], [3, 3])
        self.assertEqual(view["last_move"]["to"], [2, 3])
        self.assertIn("过关", turn.facts)

    def test_plain_moves_do_not_count_as_pushes(self):
        data = self.data
        turn = self.game.advance(data, "left", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["player"], [4, 2])
        self.assertEqual(data["boxes"], [[3, 3]])
        self.assertEqual(data["moves"], 1)
        self.assertEqual(data["pushes"], 0)
        self.assertEqual(data["total_moves"], 1)
        self.assertEqual(data["total_pushes"], 0)
        view = self.game.public(data)
        self.assertEqual(view["last_move"]["type"], "move")
        self.assertEqual(view["last_move"]["direction"], "left")
        self.assertEqual(view["last_move"]["pushed"], False)
        self.assertNotIn("from", view["last_move"])
        self.assertTrue(view["undo_available"])
        # Walking back restores the opening position but counts as another step.
        self.game.advance(data, "right", self.rng)
        self.assertEqual(data["player"], [4, 3])
        self.assertEqual(data["moves"], 2)
        self.assertEqual(data["pushes"], 0)

    def test_direction_aliases_move_the_player_the_right_way(self):
        expectations = {
            "up": (None, "up", [3, 3]), "w": (None, "up", [3, 3]), "W": (None, "up", [3, 3]),
            "ArrowUp": (None, "up", [3, 3]), "↑": (None, "up", [3, 3]),
            "down": (None, "down", [5, 3]), "s": (None, "down", [5, 3]),
            "ArrowDown": (None, "down", [5, 3]), "↓": (None, "down", [5, 3]),
            "left": (None, "left", [4, 2]), "a": (None, "left", [4, 2]),
            "ArrowLeft": (None, "left", [4, 2]), "←": (None, "left", [4, 2]),
            "right": (None, "right", [4, 4]), "d": (None, "right", [4, 4]),
            "D": (None, "right", [4, 4]), "ArrowRight": (None, "right", [4, 4]),
            "→": (None, "right", [4, 4]),
            ("direction", "up"): ("json", "up", [3, 3]),
            ("direction", "down"): ("json", "down", [5, 3]),
            ("direction", "left"): ("json", "left", [4, 2]),
            ("direction", "right"): ("json", "right", [4, 4]),
            ("action", "up"): ("json", "up", [3, 3]),
            ("action", "left"): ("json", "left", [4, 2]),
            ("action", "down"): ("json", "down", [5, 3]),
            ("action", "right"): ("json", "right", [4, 4]),
        }
        for payload, (kind, direction, expected_player) in expectations.items():
            with self.subTest(payload=repr(payload)):
                data = self.fresh()
                raw = payload
                if isinstance(payload, tuple) and kind == "json":
                    raw = json.dumps({payload[0]: payload[1]})
                elif isinstance(payload, tuple):
                    raw = payload
                turn = self.game.advance(data, raw, ExplodingRng())
                self.assertFalse(turn.finished)
                self.assertEqual(data["last_move"]["direction"], direction)
                self.assertEqual(data["player"], expected_player)
                self.assertEqual(data["moves"], 1)
                self.assertEqual(data["pushes"], 1 if direction == "up" else 0)

    def test_walking_into_a_wall_is_blocked_without_moving(self):
        data = self.data
        self.game.advance(data, "down", self.rng)   # (4,3) -> (5,3), the bottom row
        self.assertEqual(data["player"], [5, 3])
        before = copy.deepcopy(data)
        turn = self.game.advance(data, "down", self.rng)   # (6,3) is a wall
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(data["player"], before["player"])
        self.assertEqual(data["boxes"], before["boxes"])
        self.assertEqual(data["moves"], before["moves"])
        self.assertEqual(data["pushes"], before["pushes"])
        self.assertEqual(data["history"], before["history"])
        self.assertEqual(data["total_moves"], before["total_moves"])
        self.assertEqual(data["hint"], before["hint"])
        self.assertEqual(data["last_move"]["type"], "blocked")
        self.assertEqual(data["last_move"]["direction"], "down")
        self.assertEqual(data["last_move"]["reason"], "wall")
        self.assertEqual(data["event_seq"], before["event_seq"] + 1)
        self.assertIn("墙", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["last_move"]["type"], "blocked")
        self.assertEqual(view["last_move"]["reason"], "wall")
        self.assertEqual(view["moves"], 1)

    def test_box_against_a_wall_cannot_be_pushed_further(self):
        # Level 2: top box reaches its target after one push; pushing again
        # would drive it into the border wall, which must be refused.
        data = self.reach_level(1)
        self.game.advance(data, "up", self.rng)
        self.assertEqual(data["boxes"], [[1, 3], [4, 3]])
        before = copy.deepcopy(data)
        turn = self.game.advance(data, "up", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["boxes"], before["boxes"])
        self.assertEqual(data["player"], before["player"])
        self.assertEqual(data["moves"], before["moves"])
        self.assertEqual(data["pushes"], before["pushes"])
        self.assertEqual(data["history"], before["history"])
        self.assertEqual(data["last_move"]["type"], "blocked")
        self.assertEqual(data["last_move"]["reason"], "wall")
        view = self.game.public(data)
        self.assertEqual(view["boxes_on_goal"], 1)
        self.assertFalse(view["level_complete"])
        self.assertIn("墙", turn.facts)

    def test_two_boxes_in_a_row_cannot_be_pushed_together(self):
        # Build a legal-state variation of level 1 holding two adjacent boxes.
        data = self.data
        data["boxes"] = [[2, 3], [3, 3]]
        data["targets"] = [[1, 3], [2, 3]]
        before = copy.deepcopy(data)
        turn = self.game.advance(data, "up", self.rng)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(data["player"], before["player"])
        self.assertEqual(data["boxes"], before["boxes"])
        self.assertEqual(data["moves"], before["moves"])
        self.assertEqual(data["pushes"], before["pushes"])
        self.assertEqual(data["history"], before["history"])
        self.assertEqual(data["last_move"]["type"], "blocked")
        self.assertEqual(data["last_move"]["reason"], "box")
        self.assertIn("木箱", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["boxes_on_goal"], 1)
        self.assertFalse(view["level_complete"])
        self.assertEqual(view["last_move"]["reason"], "box")

    def test_multi_goal_level_waits_for_the_last_box(self):
        data = self.reach_level(1)
        self.game.advance(data, "up", self.rng)     # first box onto its target
        view = self.game.public(data)
        self.assertEqual(view["goal_count"], 2)
        self.assertEqual(view["boxes_on_goal"], 1)
        self.assertFalse(view["level_complete"])
        self.assertEqual(data["status"], "playing")
        self.game.advance(data, "down", self.rng)   # walk back to the middle
        self.assertEqual(data["player"], [3, 3])
        turn = self.game.advance(data, "down", self.rng)   # push the second box down
        self.assertEqual(data["boxes"], [[1, 3], [5, 3]])
        self.assertEqual(data["status"], "level_complete")
        self.assertFalse(turn.finished)
        view = self.game.public(data)
        self.assertEqual(view["boxes_on_goal"], 2)
        self.assertTrue(view["level_complete"])
        self.assertEqual(view["last_move"]["type"], "level_clear")

    def test_modifiers_and_extra_payload_keys_do_not_move(self):
        data = self.data
        before = copy.deepcopy(data)
        for payload in ({"direction": "up", "shift": True},
                        {"action": "up", "player": "ai"},
                        {"direction": "up", "action": "undo"},
                        {"action": "next", "force": True}):
            turn = self.game.advance(data, payload, self.rng)
            self.assertFalse(turn.finished)
            self.assert_unchanged(before, data)
            self.assertEqual(data["moves"], 0)


# ---------------------------------------------------------------------------
# Undo / reset
# ---------------------------------------------------------------------------
class UndoTests(SokobanTestCase):
    def test_undo_reverses_push_and_walk_and_is_idempotent_at_the_start(self):
        data = self.data
        turn = self.game.advance(data, "undo", self.rng)
        self.assertFalse(turn.finished)
        self.assert_unchanged(self.fresh(), data)
        self.assertIn("没有可以撤销", turn.facts)

        # Level 2 has two boxes, so pushing the top box onto its target mid-way
        # gives us a push that can be undone without having cleared the level.
        data = self.reach_level(1)
        self.game.advance(data, "left", self.rng)   # walk (3,3) -> (3,2)
        self.game.advance(data, "right", self.rng)  # walk back
        self.game.advance(data, "up", self.rng)     # push box (2,3) -> (1,3)
        self.assertEqual(data["boxes"], [[1, 3], [4, 3]])
        self.assertEqual(data["player"], [2, 3])
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["moves"], 3)
        self.assertEqual(data["pushes"], 1)
        self.assertEqual(len(data["history"]), 3)

        turn = self.game.advance(data, {"action": "undo"}, self.rng)
        self.assertEqual(data["boxes"], [[2, 3], [4, 3]])
        self.assertEqual(data["player"], [3, 3])
        self.assertEqual(data["moves"], 2)
        self.assertEqual(data["pushes"], 0)
        self.assertEqual(len(data["history"]), 2)
        self.assertTrue(turn.generated)
        self.assertIn("撤销", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["last_move"]["type"], "undo")
        self.assertEqual(view["last_move"]["direction"], "up")
        self.assertEqual(view["last_move"]["pushed"], True)
        self.assertTrue(view["undo_available"])

        self.game.advance(data, "undo", self.rng)   # undo the walk back
        self.assertEqual(data["player"], [3, 2])
        self.game.advance(data, "undo", self.rng)   # undo the walk left
        self.assertEqual(data["player"], [3, 3])
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["history"], [])
        self.assertFalse(self.game.public(data)["undo_available"])
        turn = self.game.advance(data, "undo", self.rng)
        self.assertFalse(turn.finished)
        self.assertIn("没有可以撤销", turn.facts)
        # total_* are lifetime counters and are not rolled back by undo.
        self.assertEqual(data["total_moves"], 4)  # level 1 (1) + level 2 (3)

    def test_undo_can_restore_a_solvable_position_after_a_deadlock(self):
        data = self.data
        play_sequence(self.game, data, ["left", "up", "up", "right", "down", "down"], self.rng)
        self.assertEqual(data["boxes"], [[5, 3]])
        self.assertEqual(data["player"], [4, 3])
        self.assertIsNone(solve_level(0, boxes={(5, 3)}, player=(4, 3)))
        self.game.advance(data, "undo", self.rng)
        self.game.advance(data, "undo", self.rng)
        self.assertEqual(data["boxes"], [[3, 3]])
        self.assertEqual(data["player"], [2, 3])
        self.assertIsNotNone(solve_level(0, boxes={(3, 3)}, player=(2, 3)))
        hint = self.game.hint(data)
        self.assertIn("提示", hint.facts)
        self.assertIsNotNone(self.game.public(data)["hint"])

    def test_undo_after_level_completion_is_refused_without_changing_state(self):
        data = self.data
        play_sequence(self.game, data, ["up"], self.rng)
        self.assertEqual(data["status"], "level_complete")
        before = copy.deepcopy(data)
        turn = self.game.advance(data, {"action": "undo"}, self.rng)
        self.assertFalse(turn.finished)
        self.assert_unchanged(before, data)
        self.assertIn("下一关", turn.facts)
        self.assertIn("没有改动", turn.facts)

    def test_history_is_bounded_to_the_last_max_history_steps(self):
        data = self.data
        for _ in range(MAX_HISTORY + 25):
            self.game.advance(data, "left", self.rng)
            self.game.advance(data, "right", self.rng)
        self.assertEqual(data["moves"], 2 * (MAX_HISTORY + 25))
        self.assertEqual(data["pushes"], 0)
        self.assertEqual(len(data["history"]), MAX_HISTORY)
        self.assertEqual(data["total_moves"], 2 * (MAX_HISTORY + 25))
        undone = 0
        while self.game.public(data)["undo_available"]:
            self.game.advance(data, "undo", self.rng)
            undone += 1
            self.assertLessEqual(undone, MAX_HISTORY)
        self.assertEqual(undone, MAX_HISTORY)
        self.assertEqual(data["moves"], 2 * (MAX_HISTORY + 25) - MAX_HISTORY)
        self.assertEqual(data["history"], [])
        self.assertFalse(self.game.public(data)["undo_available"])
        self.assertIn("没有可以撤销", self.game.advance(data, "undo", self.rng).facts)


class ResetTests(SokobanTestCase):
    def test_reset_restores_the_current_level_only(self):
        data = self.reach_level(1)
        self.game.advance(data, "up", self.rng)
        self.game.advance(data, "down", self.rng)
        self.game.advance(data, "down", self.rng)
        self.assertEqual(data["status"], "level_complete")
        self.assertTrue(self.game.public(data)["level_complete"])
        before = copy.deepcopy(data)
        turn = self.game.advance(data, {"action": "reset"}, self.rng)
        self.assertFalse(turn.finished)
        self.assert_unchanged(before, data)
        self.assertIn("下一关", turn.facts)
        self.assertIn("没有改动", turn.facts)

    def test_reset_mid_level_clears_counters_history_and_hint(self):
        data = self.data
        self.game.advance(data, "left", self.rng)
        self.game.advance(data, "right", self.rng)
        self.game.advance(data, "down", self.rng)
        self.game.hint(data)
        self.assertIsNotNone(self.game.public(data)["hint"])
        turn = self.game.advance(data, "reset", self.rng)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(data["boxes"], [[3, 3]])
        self.assertEqual(data["player"], [4, 3])
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["pushes"], 0)
        self.assertEqual(data["history"], [])
        self.assertIsNone(data["hint"])
        self.assertEqual(data["status"], "playing")
        view = self.game.public(data)
        self.assertEqual(view["last_move"]["type"], "reset")
        self.assertEqual(view["last_move"]["level"], 1)
        self.assertFalse(view["undo_available"])
        self.assertFalse(view["level_complete"])
        self.assertEqual(view["total_moves"], 3)   # lifetime counter is kept
        self.assertEqual(data["levels_cleared"], 0)
        # The reset level is fully playable again.
        self.game.advance(data, "up", self.rng)
        self.assertEqual(data["status"], "level_complete")

    def test_reset_on_a_later_level_keeps_previous_progress(self):
        data = self.reach_level(2)
        self.assertEqual(data["levels_cleared"], 2)
        total_before = data["total_moves"]
        self.game.advance(data, "left", self.rng)   # walk left from (6,2) to (6,1)
        self.game.advance(data, "right", self.rng)  # walk back to (6,2)
        self.game.advance(data, "reset", self.rng)
        self.assertEqual(data["level"], 2)
        self.assertEqual(data["levels_cleared"], 2)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["total_moves"], total_before + 2)
        self.assertEqual(data["player"], [6, 2])
        self.assertEqual(data["boxes"], [[1, 3], [5, 3]])
        # Continue: resetting did not undo the cleared levels.
        _, steps = solve_level(2)
        play_sequence(self.game, data, steps, self.rng)
        self.assertEqual(data["status"], "level_complete")
        self.assertEqual(data["levels_cleared"], 3)
        self.game.advance(data, {"action": "next"}, self.rng)
        self.assertEqual(data["level"], 3)

    def test_reset_and_undo_after_stop_or_win_are_harmless(self):
        data = self.data
        self.game.concede(data)
        before = copy.deepcopy(data)
        for payload in ("up", "undo", "reset", "next"):
            turn = self.game.advance(data, payload, self.rng)
            self.assertFalse(turn.finished)
            self.assert_unchanged(before, data)


# ---------------------------------------------------------------------------
# Next, progression and the final outcome
# ---------------------------------------------------------------------------
class ProgressionTests(SokobanTestCase):
    def test_next_before_clearing_is_a_harmless_no_op(self):
        data = self.data
        before = copy.deepcopy(data)
        turn = self.game.advance(data, {"action": "next"}, self.rng)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assert_unchanged(before, data)
        self.assertIn("还没完成", turn.facts)
        self.assertEqual(data["level"], 0)
        self.assertEqual(data["status"], "playing")
        # Walking / pushing a bit does not change the rule either.
        self.game.advance(data, "left", self.rng)
        self.game.hint(data)
        before = copy.deepcopy(data)
        self.game.advance(data, "next", self.rng)
        self.assert_unchanged(before, data)

    def test_next_after_clearing_loads_a_fresh_level_and_keeps_totals(self):
        data = self.data
        play_sequence(self.game, data, ["up"], self.rng)
        self.assertEqual(data["status"], "level_complete")
        self.assertEqual(data["levels_cleared"], 1)
        self.game.hint(data)
        turn = self.game.advance(data, {"action": "next"}, self.rng)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(data["level"], 1)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["pushes"], 0)
        self.assertEqual(data["history"], [])
        self.assertIsNone(data["hint"])
        self.assertEqual(data["total_moves"], 1)
        self.assertEqual(data["total_pushes"], 1)
        self.assertEqual(data["levels_cleared"], 1)
        self.assertEqual(data["event_seq"], 3)
        view = self.game.public(data)
        self.assertEqual(view["level"], 2)
        self.assertEqual(view["level_name"], LEVEL_NAMES[1])
        self.assertEqual(view["last_move"], {"seq": 3, "type": "next", "level": 2})
        self.assertFalse(view["undo_available"])
        self.assertFalse(view["level_complete"])
        self.assertEqual(view["boxes_on_goal"], 0)
        self.assertEqual(view["goal_count"], 2)
        self.assertEqual(view["boxes"], [[2, 3], [4, 3]])
        self.assertEqual(view["player"], [3, 3])
        self.assertIn("第 2/7 关", turn.facts)
        self.assertIn("一上一下", turn.facts)

    def test_a_second_next_when_not_cleared_is_ignored(self):
        data = self.reach_level(1)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, {"action": "next"}, self.rng)
        self.assertFalse(turn.finished)
        self.assert_unchanged(before, data)
        self.assertIn("还没完成", turn.facts)

    def test_next_cannot_skip_or_repeat_levels_from_a_finished_run(self):
        data = self.data
        for index in range(TOTAL_LEVELS - 1):
            _, steps = solve_level(index)
            play_sequence(self.game, data, steps, self.rng)
            self.assertEqual(data["status"], "level_complete")
            self.game.advance(data, {"action": "next"}, self.rng)
        _, steps = solve_level(TOTAL_LEVELS - 1)
        turns = play_sequence(self.game, data, steps, self.rng)
        self.assertEqual(data["status"], "won")
        self.assertTrue(turns[-1].finished)
        self.assertEqual(turns[-1].outcome, "puzzle_win")
        self.assertEqual(data["levels_cleared"], TOTAL_LEVELS)
        self.assertEqual(self.game.public(data)["status"], "won")
        self.assertTrue(self.game.public(data)["level_complete"])
        self.assertFalse(self.game.public(data)["undo_available"])
        before = copy.deepcopy(data)
        turn = self.game.advance(data, {"action": "next"}, self.rng)
        self.assertFalse(turn.finished)
        self.assert_unchanged(before, data)
        self.assertIn("没有下一关", turn.facts)
        # Any further movement, undo, reset or hint on the won run is inert.
        for payload in ("up", "undo", "reset", {"action": "next"}):
            before = copy.deepcopy(data)
            turn = self.game.advance(data, payload, self.rng)
            self.assertFalse(turn.finished)
            self.assert_unchanged(before, data)
        before = copy.deepcopy(data)
        hint = self.game.hint(data)
        self.assertTrue(hint.generated)
        self.assert_unchanged(before, data)
        self.assertIn("通关", hint.facts)

    def test_intermediate_turns_are_not_finished_and_only_the_last_wins(self):
        data = self.data
        for index in range(TOTAL_LEVELS):
            _, steps = solve_level(index)
            turns = play_sequence(self.game, data, steps, self.rng)
            if index < TOTAL_LEVELS - 1:
                self.assertTrue(all(not turn.finished for turn in turns))
                self.assertTrue(all(turn.outcome == "" for turn in turns))
                self.assertEqual(data["status"], "level_complete")
                self.assertTrue(self.game.public(data)["level_complete"])
                self.assertNotEqual(self.game.public(data)["status"], "won")
                self.game.advance(data, "next", self.rng)
            else:
                self.assertTrue(turns[-1].finished)
                self.assertEqual(turns[-1].outcome, "puzzle_win")
                self.assertEqual(turns[-1].feeling, "impressed")
                self.assertEqual(data["status"], "won")
        self.assertEqual(data["total_moves"], sum(len(solve_level(i)[1]) for i in range(TOTAL_LEVELS)))
        self.assertEqual(data["total_pushes"], sum(EXPECTED_MIN_PUSHES))

    def test_level_transition_keeps_public_level_data_in_sync(self):
        data = self.data
        for index in range(TOTAL_LEVELS):
            view = self.game.public(data)
            self.assertEqual(view["level"], index + 1)
            self.assertEqual(view["total_levels"], TOTAL_LEVELS)
            self.assertEqual(view["level_name"], LEVEL_NAMES[index])
            self.assertEqual(view["boxes_on_goal"], 0)
            self.assertEqual(view["goal_count"], len([c for c in view["targets"]]))
            self.assertEqual(len(view["boxes"]), view["goal_count"])
            if index < TOTAL_LEVELS - 1:
                _, steps = solve_level(index)
                play_sequence(self.game, data, steps, self.rng)
                self.game.advance(data, {"action": "next"}, self.rng)


# ---------------------------------------------------------------------------
# Hint invariants
# ---------------------------------------------------------------------------
class HintTests(SokobanTestCase):
    def assert_board_unchanged(self, before, after):
        for key in ("boxes", "player", "moves", "pushes", "total_moves", "total_pushes",
                    "history", "status", "level", "levels_cleared", "event_seq", "last_move"):
            self.assertEqual(before[key], after[key], f"hint changed {key!r}")

    def test_hint_only_marks_a_direction_and_never_changes_the_board(self):
        for index in range(TOTAL_LEVELS):
            with self.subTest(level=index + 1):
                data = self.reach_level(index, self.fresh())
                before = copy.deepcopy(data)
                turn = self.game.hint(data)
                self.assertIsInstance(turn, Turn)
                self.assertTrue(turn.generated)
                self.assertFalse(turn.finished)
                self.assert_board_unchanged(before, data)
                self.assertIn("提示", turn.facts)
                self.assertIn("不会改动棋盘", turn.facts)
                hint = data["hint"]
                self.assertEqual(set(hint), HINT_KEYS)
                self.assertIn(hint["direction"], DELTAS)
                self.assertIn(hint["kind"], ("move", "push"))
                view = self.game.public(data)
                self.assertEqual(view["hint"], hint)
                self.assertEqual(set(view["hint"]), HINT_KEYS)
                # `kind` must match what the hinted step actually does.
                dr, dc = DELTAS[hint["direction"]]
                pr, pc = data["player"]
                expected_kind = "push" if [pr + dr, pc + dc] in data["boxes"] else "move"
                self.assertEqual(hint["kind"], expected_kind)
                # Following the hint is always a legal, state-changing step and
                # leaves a position the independent solver can still finish.
                turn = self.game.advance(data, hint["direction"], ExplodingRng())
                self.assertFalse(turn.finished)
                self.assertEqual(data["moves"], before["moves"] + 1)
                self.assertEqual(data["pushes"], before["pushes"] + (1 if expected_kind == "push" else 0))
                self.assertIsNone(self.game.public(data)["hint"])
                remaining = solve_level(index, boxes={tuple(c) for c in data["boxes"]},
                                        player=tuple(data["player"]))
                self.assertIsNotNone(remaining, "position reached by following the hint must stay solvable")
                self.assertEqual(remaining[0], EXPECTED_MIN_PUSHES[index] - data["pushes"])

    def test_hint_is_cleared_by_a_successful_move_and_persists_across_invalid_input(self):
        data = self.data
        self.game.hint(data)
        self.assertIsNotNone(data["hint"])
        before = copy.deepcopy(data)
        for bad in ("north", "{", "[]", {"direction": "up", "extra": 1}):
            self.game.advance(data, bad, self.rng)
            self.assert_unchanged(before, data)
            self.assertIsNotNone(self.game.public(data)["hint"])
        self.game.advance(data, "up", self.rng)
        self.assertIsNone(data["hint"])
        self.assertIsNone(self.game.public(data)["hint"])

    def test_following_hints_alone_clears_the_first_level(self):
        data = self.data
        turns = 0
        while data["status"] == "playing":
            before = copy.deepcopy(data)
            hint = self.game.hint(data)
            self.assertIn("提示", hint.facts)
            direction = data["hint"]["direction"]
            self.assert_board_unchanged(before, data)
            self.game.advance(data, direction, self.rng)
            turns += 1
            self.assertLess(turns, 20)
        self.assertEqual(data["status"], "level_complete")
        self.assertEqual(turns, 1)

    def test_following_hints_alone_clears_the_final_level(self):
        data = self.reach_level(TOTAL_LEVELS - 1)
        steps = 0
        while data["status"] == "playing":
            hint = self.game.hint(data)
            direction = data["hint"]["direction"]
            self.assertIn("提示", hint.facts)
            self.game.advance(data, direction, self.rng)
            steps += 1
            self.assertLess(steps, 200)
        self.assertEqual(data["status"], "won")
        self.assertGreater(steps, 20)
        self.assertEqual(data["pushes"], EXPECTED_MIN_PUSHES[-1])

    def test_hint_reports_unsolvable_positions_and_suggests_undo_or_reset(self):
        data = self.data
        play_sequence(self.game, data, ["left", "up", "up", "right", "down", "down"], self.rng)
        self.assertEqual(data["boxes"], [[5, 3]])
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assert_board_unchanged(before, data)
        self.assertIsNone(data["hint"])
        self.assertIsNone(self.game.public(data)["hint"])
        self.assertIn("没有办法", turn.facts)
        self.assertIn("撤销", turn.facts)
        self.assertIn("重置", turn.facts)
        # The advice is accurate: undo restores a solvable position.
        self.game.advance(data, "undo", self.rng)
        self.game.advance(data, "undo", self.rng)
        self.assertIsNotNone(self.game.hint(data).facts)
        self.assertIsNotNone(data["hint"])
        self.assertIsNotNone(solve_level(0, boxes={tuple(c) for c in data["boxes"]},
                                         player=tuple(data["player"])))

    def test_hint_is_inert_after_the_level_is_clear_or_the_run_has_ended(self):
        data = self.data
        play_sequence(self.game, data, ["up"], self.rng)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(before, data)
        self.assertIn("下一关", turn.facts)

        stopped = self.fresh()
        self.game.concede(stopped)
        before = copy.deepcopy(stopped)
        turn = self.game.hint(stopped)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(before, stopped)
        self.assertIn("收起来", turn.facts)

        won = self.reach_level(TOTAL_LEVELS - 1)
        _, steps = solve_level(TOTAL_LEVELS - 1)
        play_sequence(self.game, won, steps, self.rng)
        before = copy.deepcopy(won)
        turn = self.game.hint(won)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(before, won)
        self.assertIn("通关", turn.facts)


# ---------------------------------------------------------------------------
# Public projection safety
# ---------------------------------------------------------------------------
class PublicViewTests(SokobanTestCase):
    def test_public_view_is_an_explicit_json_safe_allowlist(self):
        data = self.data
        self.game.hint(data)
        view = self.game.public(data)
        self.assertEqual(set(view), EXPECTED_PUBLIC_KEYS)
        self.assertEqual(set(view), set(PUBLIC_KEYS))
        encoded = json.dumps(view, ensure_ascii=False)
        json.loads(encoded)
        for key in ("history", "levels", "solution", "solutions", "answer", "answers",
                    "rng", "seed", "future", "next_level", "private", "state"):
            self.assertNotIn(key, view)
            self.assertNotIn(f'"{key}"', encoded)
        # Coordinates are plain JSON lists of two ints.
        for key in ("walls", "floor", "targets", "boxes", "player"):
            container = view[key]
            if key == "player":
                cells = [container]
            else:
                self.assertIsInstance(container, list)
                cells = container
            for cell in cells:
                self.assertIs(type(cell), list, key)
                self.assertEqual(len(cell), 2)
                self.assertIs(type(cell[0]), int)
                self.assertIs(type(cell[1]), int)
        self.assertIs(type(view["rows"]), int)
        self.assertIs(type(view["cols"]), int)
        self.assertIs(type(view["moves"]), int)
        self.assertIs(type(view["undo_available"]), bool)
        self.assertIs(type(view["level_complete"]), bool)
        for key in ("walls", "floor", "targets", "boxes"):
            self.assertLessEqual(len(encoded), 5000)
        self.assertEqual(len(view["walls"]) + len(view["floor"]), view["rows"] * view["cols"])

    def test_public_never_leaks_later_level_maps_or_names(self):
        data = self.data
        view = self.game.public(data)
        encoded = json.dumps(view, ensure_ascii=False)
        for later in range(1, TOTAL_LEVELS):
            self.assertNotIn(LEVEL_NAMES[later], encoded)
            self.assertNotIn(LEVEL_NAMES[later].split(" · ", 1)[-1], encoded)
        # Level 2's two-box row pattern and level 3's divider wall must not appear.
        self.assertNotIn("--$--", encoded)
        self.assertNotIn([3, 4], view["walls"])   # level 3 divider wall
        self.assertIn([3, 4], view["floor"])
        self.assertNotIn([4, 4], view["walls"])   # level 4 divider wall
        self.assertIn([4, 4], view["floor"])
        self.assertNotIn([4, 2], view["walls"])   # level 4 wall row
        self.assertEqual(view["level"], 1)
        self.assertEqual(view["goal_count"], 1)
        self.assertEqual(len(view["boxes"]), 1)
        self.assertEqual(len(view["targets"]), 1)

    def test_public_lists_are_detached_copies(self):
        data = self.data
        before = copy.deepcopy(data)
        view = self.game.public(data)
        view["boxes"].append([1, 1])
        view["boxes"][0][0] = 99
        view["walls"][0][0] = 77
        view["player"][0] = 66
        view["targets"].clear()
        view["floor"].clear()
        self.assertEqual(data, before)
        # A fresh call is unaffected by mutating a previous projection.
        fresh = self.game.public(data)
        self.assertEqual(fresh["boxes"], [[3, 3]])
        self.assertEqual(fresh["player"], [4, 3])
        self.assertEqual(set(fresh), EXPECTED_PUBLIC_KEYS)

    def test_public_undo_available_tracks_history_and_status(self):
        data = self.data
        self.assertFalse(self.game.public(data)["undo_available"])
        self.game.advance(data, "left", self.rng)
        self.assertTrue(self.game.public(data)["undo_available"])
        self.game.advance(data, "undo", self.rng)
        self.assertFalse(self.game.public(data)["undo_available"])
        play_sequence(self.game, data, ["up"], self.rng)
        self.assertFalse(self.game.public(data)["undo_available"])
        self.game.advance(data, {"action": "next"}, self.rng)
        self.assertFalse(self.game.public(data)["undo_available"])

    def test_last_move_only_publishes_allowlisted_fields(self):
        data = self.data
        self.assertEqual(set(self.game.public(data)["last_move"]), {"seq", "type", "level"})
        self.game.advance(data, "left", self.rng)
        event = self.game.public(data)["last_move"]
        self.assertTrue(set(event) <= EVENT_KEYS)
        self.assertEqual(event["type"], "move")
        self.game.advance(data, "down", self.rng)
        self.game.advance(data, "down", self.rng)  # blocked at the bottom wall
        event = self.game.public(data)["last_move"]
        self.assertTrue(set(event) <= EVENT_KEYS)
        self.assertEqual(event["type"], "blocked")
        self.assertEqual(event["reason"], "wall")
        self.game.advance(data, "undo", self.rng)
        event = self.game.public(data)["last_move"]
        self.assertTrue(set(event) <= EVENT_KEYS)
        self.assertEqual(event["type"], "undo")
        self.game.advance(data, "reset", self.rng)
        event = self.game.public(data)["last_move"]
        self.assertTrue(set(event) <= EVENT_KEYS)
        self.assertEqual(event["type"], "reset")

    def test_public_does_not_return_internal_containers(self):
        data = self.data
        view = self.game.public(data)
        self.assertIsNot(view, data)
        for key in ("walls", "floor", "targets", "boxes", "player"):
            self.assertIsNot(view[key], data.get(key))
        self.assertNotIsInstance(view["boxes"], set)
        self.assertNotIsInstance(view["targets"], set)
        self.assertNotIsInstance(view["walls"], set)
        self.assertNotIsInstance(view["floor"], set)
        self.assertNotIsInstance(view["hint"], set)
        self.assertNotIsInstance(view["last_move"], set)
        for key in ("walls", "floor", "targets", "boxes"):
            for cell in view[key]:
                self.assertNotIsInstance(cell, tuple)


# ---------------------------------------------------------------------------
# Concede / restart / serialisation
# ---------------------------------------------------------------------------
class ConcedeAndRestartTests(SokobanTestCase):
    def test_concede_mid_level_stops_the_run_and_preserves_progress(self):
        data = self.reach_level(2)
        self.game.advance(data, "left", self.rng)
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["level"], 2)
        self.assertEqual(data["player"], before["player"])
        self.assertEqual(data["boxes"], before["boxes"])
        self.assertEqual(data["moves"], before["moves"])
        self.assertIn("第 3/7 关", turn.facts)
        self.assertIn("收在这里", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertFalse(view["undo_available"])
        self.assertEqual(view["last_move"]["type"], "stopped")
        self.assertFalse(view["level_complete"])

    def test_concede_is_idempotent_once_stopped(self):
        data = self.data
        first = self.game.concede(data)
        before = copy.deepcopy(data)
        second = self.game.concede(data)
        self.assertEqual(first.outcome, "stopped")
        self.assertEqual(second.outcome, "stopped")
        self.assertTrue(second.finished)
        self.assert_unchanged(before, data)
        self.assertEqual(first.facts, second.facts)

    def test_concede_on_a_cleared_level_records_the_cleared_count(self):
        data = self.data
        play_sequence(self.game, data, ["up"], self.rng)
        self.assertEqual(data["status"], "level_complete")
        self.game.advance(data, {"action": "next"}, self.rng)
        self.game.advance(data, "left", self.rng)
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertIn("已通关 1 关", turn.facts)
        self.assertEqual(self.game.public(data)["status"], "stopped")
        self.assertFalse(self.game.public(data)["undo_available"])
        self.assertEqual(data["moves"], before["moves"])

    def test_concede_after_clearing_a_level_with_boxes_on_goal(self):
        data = self.data
        play_sequence(self.game, data, ["up"], self.rng)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertIn("已完成第 1/7 关", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertTrue(view["level_complete"])
        self.assertEqual(view["boxes_on_goal"], 1)

    def test_concede_on_a_finished_win_keeps_puzzle_win(self):
        data = self.data
        for index in range(TOTAL_LEVELS):
            _, steps = solve_level(index)
            play_sequence(self.game, data, steps, self.rng)
            if index < TOTAL_LEVELS - 1:
                self.game.advance(data, "next", self.rng)
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assert_unchanged(before, data)

    def test_restart_returns_to_level_one_and_ignores_untrusted_previous_view(self):
        data = self.reach_level(3)
        previous = {"level": 6, "status": "won", "boxes": "hack", "history": [[1]]}
        fresh = self.game.restart({}, ExplodingRng(), previous)
        expected = self.game.start({}, ExplodingRng())
        self.assertEqual(fresh, expected)
        self.assertEqual(fresh["level"], 0)
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(fresh["moves"], 0)
        self.assertEqual(fresh["levels_cleared"], 0)
        self.assertEqual(fresh["total_moves"], 0)
        self.assertIsNone(self.game.public(fresh)["hint"])
        self.assertEqual(self.game.public(fresh)["level"], 1)
        # The fresh run is playable from the beginning again.
        self.game.advance(fresh, "up", ExplodingRng())
        self.game.advance(fresh, "up", ExplodingRng())
        self.assertEqual(fresh["status"], "level_complete")

    def test_private_state_survives_json_roundtrip_between_requests(self):
        data = self.reach_level(1)   # in level 2, where one push does not end the level
        self.game.advance(data, "left", self.rng)
        self.game.advance(data, "right", self.rng)
        self.game.advance(data, "up", self.rng)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["boxes"], [[1, 3], [4, 3]])
        restored = roundtrip(data)
        self.assertEqual(restored, data)
        self.assertEqual(self.game.public(restored), self.game.public(data))
        # Undo still restores the box after a reload.
        self.game.advance(restored, "undo", ExplodingRng())
        self.assertEqual(restored["boxes"], [[2, 3], [4, 3]])
        self.assertEqual(restored["player"], [3, 3])
        self.assertEqual(restored["moves"], 2)
        # Finish the level and continue on the deserialised state.
        self.game.advance(restored, "up", ExplodingRng())
        self.game.advance(restored, "down", ExplodingRng())
        self.game.advance(restored, "down", ExplodingRng())
        self.assertEqual(restored["status"], "level_complete")
        nxt = roundtrip(restored)
        self.game.advance(nxt, {"action": "next"}, ExplodingRng())
        self.assertEqual(nxt["level"], 2)
        self.assertEqual(nxt["status"], "playing")
        self.assertEqual(self.game.public(nxt)["level"], 3)


# ---------------------------------------------------------------------------
# Robustness: malformed input, state integrity, no randomness
# ---------------------------------------------------------------------------
class RobustnessTests(SokobanTestCase):
    BAD_PAYLOADS = (
        "", "   ", "abc", "north", "up up", "up,down", "move up", "null", "true",
        "false", "0", "3.5", "[]", "[1, 2]", "{}", '{"direction":"up"} trailing',
        '{"direction":"up",}', '{"direction":"up"', '{"direction": "north"}',
        '{"direction": 1}', '{"direction": null}', '{"direction": true}',
        '{"direction": ["up"]}', '{"direction": "up", "extra": 1}',
        '{"direction": "up", "action": "undo"}', '{"action": "undo", "extra": 1}',
        '{"action": "jump"}', '{"action": 1}', '{"action": null}',
        '{"action": ["undo"]}', '{"Foo": "up"}', '{"up": true}',
        '{"action": "undo"} {}', "[" * 300 + "]" * 300, "up " * 200,
        None, True, False, 0, 1, 3.5, [], ["up"], (), ("up",), set(), {"up"},
        b"up", b'{"direction":"up"}', object(), {},
        {"direction": None}, {"direction": "north"}, {"direction": 1},
        {"direction": True}, {"direction": ["up"]}, {"direction": "up", "extra": 1},
        {"direction": "up", "action": "undo"}, {"action": "undo", "extra": 1},
        {"action": "jump"}, {"action": ["undo"]}, {"action": None}, {"foo": "up"},
        {"action": "next", "x": 1}, {"action": "reset", "force": True},
    )

    def test_every_bad_payload_leaves_state_completely_untouched(self):
        data = self.data
        # Put the game in a non-trivial mid-level position first.
        self.game.advance(data, "left", self.rng)
        self.game.advance(data, "right", self.rng)
        self.game.advance(data, "up", self.rng)
        self.game.hint(data)
        for payload in self.BAD_PAYLOADS:
            with self.subTest(payload=repr(payload)):
                before = copy.deepcopy(data)
                turn = self.game.advance(data, payload, self.rng)
                self.assertIsInstance(turn, Turn)
                self.assertFalse(turn.finished)
                self.assertEqual(turn.outcome, "")
                self.assertTrue(turn.generated)
                self.assert_unchanged(before, data)

    def test_bad_payloads_on_every_phase_do_not_break_anything(self):
        # playing (fresh), level_complete, stopped, won
        scenarios = []
        fresh = self.fresh()
        scenarios.append(("playing", fresh))
        cleared = self.fresh()
        play_sequence(self.game, cleared, ["up"], self.rng)
        scenarios.append(("level_complete", cleared))
        stopped = self.fresh()
        self.game.concede(stopped)
        scenarios.append(("stopped", stopped))
        won = self.reach_level(TOTAL_LEVELS - 1)
        _, steps = solve_level(TOTAL_LEVELS - 1)
        play_sequence(self.game, won, steps, self.rng)
        scenarios.append(("won", won))
        for label, data in scenarios:
            for payload in ("", "{}", "north", '{"direction": 5}', {"action": "undo", "x": 1}, None, 7, []):
                with self.subTest(phase=label, payload=repr(payload)):
                    before = copy.deepcopy(data)
                    turn = self.game.advance(data, payload, self.rng)
                    self.assertFalse(turn.finished)
                    self.assert_unchanged(before, data)

    def test_every_action_is_rejected_from_an_invalid_stopped_or_won_state_cleanly(self):
        for terminal in ("stopped", "won"):
            data = self.reach_level(TOTAL_LEVELS - 1, self.fresh())
            if terminal == "stopped":
                self.game.concede(data)
            else:
                _, steps = solve_level(TOTAL_LEVELS - 1)
                play_sequence(self.game, data, steps, self.rng)
            before = copy.deepcopy(data)
            for payload in ("up", "down", "left", "right", "undo", "reset", "next",
                            {"direction": "left"}, {"action": "undo"},
                            {"action": "reset"}, {"action": "next"}):
                with self.subTest(terminal=terminal, payload=repr(payload)):
                    turn = self.game.advance(data, payload, self.rng)
                    self.assertFalse(turn.finished)
                    self.assertTrue(turn.generated)
                    self.assert_unchanged(before, data)

    def test_exploding_rng_is_never_touched_by_any_entry_point(self):
        rng = ExplodingRng()
        game = SokobanGame()
        data = game.start({}, rng)
        game.opening(data)
        game.instructions(data)
        game.controls(data)
        game.public(data)
        game.scene_details(game.public(data))
        game.describe_action(data, "up")
        game.hint(data)
        game.advance(data, "up", rng)
        game.advance(data, "up", rng)
        game.advance(data, {"action": "next"}, rng)
        game.advance(data, "undo", rng)
        game.advance(data, "reset", rng)
        game.hint(data)
        game.restart({}, rng, {"level": 99})
        game.concede(data)
        self.assertEqual(rng.calls, 0)

    def test_rng_is_not_consumed_even_by_invalid_or_blocked_inputs(self):
        rng = FixedRng()
        data = self.game.start({}, rng)
        self.game.advance(data, "garbage", rng)
        self.game.advance(data, {"direction": "north"}, rng)
        self.game.advance(data, "up", rng)
        self.game.advance(data, "up", rng)     # blocked: box against the wall
        self.game.hint(data)
        self.game.advance(data, "next", rng)   # harmless when not cleared
        self.game.concede(data)
        self.assertEqual(rng.calls, 0)

    def test_repeated_identical_inputs_are_deterministic(self):
        def scenario(payload):
            data = self.fresh()
            self.game.advance(data, "left", self.rng)
            self.game.advance(data, payload, self.rng)
            return data
        for payload in ("right", {"direction": "up"}, "down", {"action": "undo"}):
            self.assertEqual(scenario(payload), scenario(payload))

    def test_state_remains_json_serialisable_after_every_event_kind(self):
        data = self.data
        events = ["left", "right", "up", "down", "down", "undo", "up", "up",
                  {"action": "next"}, "up", "up", "reset"]
        for payload in events:
            self.game.advance(data, payload, self.rng)
            json.dumps(data, ensure_ascii=False)
            json.dumps(self.game.public(data), ensure_ascii=False)
            self.assertEqual(json.loads(json.dumps(data, ensure_ascii=False)), data)

    def test_advance_is_tolerant_when_the_private_state_is_missing_fields(self):
        for broken in (None, {}, [], "state", 3, {"level": 0}):
            with self.subTest(broken=repr(broken)):
                turn = self.game.advance(broken, "up", self.rng)
                self.assertIsInstance(turn, Turn)
                self.assertFalse(turn.finished)
                self.assertTrue(turn.generated)

    def test_concede_tolerates_broken_state(self):
        for broken in (None, {}, [], "state", 3):
            turn = self.game.concede(broken)
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "stopped")


# ---------------------------------------------------------------------------
# Narrative helpers
# ---------------------------------------------------------------------------
class NarrativeTests(SokobanTestCase):
    def test_describe_action_covers_all_actions_and_invalid_input(self):
        for payload, expected in (
            ("up", "上"), ("down", "下"), ("left", "左"), ("right", "右"),
            ("w", "上"), ("s", "下"), ("a", "左"), ("d", "右"),
            ('{"direction":"up"}', "上"), ("↑", "上"), ("←", "左"),
        ):
            with self.subTest(payload=payload):
                text = self.game.describe_action(self.data, payload)
                self.assertIn("推箱子", text)
                self.assertIn(expected, text)
        for payload in ("undo", '{"action":"undo"}', "撤销"):
            text = self.game.describe_action(self.data, payload)
            self.assertIn("撤销", text)
        for payload in ("reset", '{"action":"reset"}', "重置"):
            text = self.game.describe_action(self.data, payload)
            self.assertIn("重置", text)
        self.assertIn("下一关", self.game.describe_action(self.data, "next"))
        for payload in ("", "north", "{}", None, 3, [], {"direction": "up", "x": 1}):
            text = self.game.describe_action(self.data, payload)
            self.assertIn("无效", text)

    def test_scene_details_cover_playing_cleared_stopped_and_won(self):
        game = self.game
        playing = game.scene_details(game.public(self.data))
        self.assertIsInstance(playing, dict)
        self.assertEqual(playing["level"], 1)
        self.assertEqual(playing["total_levels"], TOTAL_LEVELS)
        self.assertEqual(playing["progress"], "0/1")
        self.assertEqual(playing["boxes_on_goal"], 0)
        self.assertEqual(playing["goal_count"], 1)
        self.assertEqual(playing["moves"], 0)
        self.assertEqual(playing["pushes"], 0)
        self.assertEqual(playing["status"], "playing")
        self.assertFalse(playing["level_complete"])
        self.assertIn("第 1/7 关", playing["summary"])
        self.assertIn("0/1", playing["summary"])
        self.assertIn("0 步", playing["summary"])
        for key in ("summary", "progress", "level", "total_levels", "level_name", "moves",
                    "pushes", "total_moves", "total_pushes", "boxes_on_goal", "goal_count",
                    "levels_cleared", "level_complete", "status", "outcome", "last_action", "hint"):
            self.assertIn(key, playing)

        # After one move + hint in the middle of a level.
        played = self.reach_level(1)
        game.advance(played, "up", self.rng)
        hint = game.hint(played)
        details = game.scene_details({**game.public(played), "outcome": ""})
        self.assertEqual(details["level"], 2)
        self.assertEqual(details["progress"], "1/2")
        self.assertEqual(details["moves"], 1)
        self.assertEqual(details["pushes"], 1)
        self.assertEqual(details["levels_cleared"], 1)
        self.assertIn("第 2/7 关", details["summary"])
        self.assertIn("1/2", details["summary"])
        self.assertIn("最近动作", details["summary"])
        self.assertIn("推箱", details["summary"])
        self.assertTrue(details["last_action"])
        self.assertIn("提示", details["hint"])
        self.assertIn("提示", details["summary"])

        # After the level is cleared (waiting for next).
        game.advance(played, "down", self.rng)
        game.advance(played, "down", self.rng)
        details = game.scene_details({**game.public(played), "outcome": ""})
        self.assertEqual(details["status"], "level_complete")
        self.assertTrue(details["level_complete"])
        self.assertEqual(details["progress"], "2/2")
        self.assertIn("本关完成", details["summary"])
        self.assertIn("下一关", details["summary"])

        # Stopped mid-run.
        stopped = self.fresh()
        game.advance(stopped, "left", self.rng)
        game.concede(stopped)
        details = game.scene_details({**game.public(stopped), "outcome": "stopped"})
        self.assertEqual(details["status"], "stopped")
        self.assertEqual(details["outcome"], "stopped")
        self.assertFalse(details["level_complete"])
        self.assertIn("主动结束", details["summary"])
        self.assertIn("0/1", details["summary"])

        # Fully won run.
        won = self.reach_level(TOTAL_LEVELS - 1)
        _, steps = solve_level(TOTAL_LEVELS - 1)
        play_sequence(game, won, steps, self.rng)
        details = game.scene_details({**game.public(won), "outcome": "puzzle_win"})
        self.assertEqual(details["status"], "won")
        self.assertEqual(details["outcome"], "puzzle_win")
        self.assertTrue(details["level_complete"])
        self.assertEqual(details["level"], TOTAL_LEVELS)
        self.assertEqual(details["levels_cleared"], TOTAL_LEVELS)
        self.assertIn("七关全部通关", details["summary"])
        self.assertIn("推箱", details["summary"])
        self.assertEqual(details["progress"], "4/4")

    def test_scene_details_tolerates_bad_or_partial_views(self):
        game = self.game
        for broken in (None, [], "view", 3, True, {}):
            with self.subTest(broken=repr(broken)):
                details = game.scene_details(broken)
                if broken == {}:
                    self.assertIsInstance(details, dict)
                    self.assertEqual(details["total_levels"], TOTAL_LEVELS)
                    self.assertEqual(details["level"], 1)
                    self.assertIn("summary", details)
                else:
                    self.assertIsNone(details)
        odd = {"level": "9", "total_levels": -1, "goal_count": "x", "boxes_on_goal": 99,
               "moves": True, "pushes": None, "status": "nonsense", "last_move": "oops",
               "hint": {"direction": "north"}}
        details = game.scene_details(odd)
        self.assertIsInstance(details, dict)
        self.assertEqual(details["level"], 1)
        self.assertEqual(details["total_levels"], TOTAL_LEVELS)
        self.assertEqual(details["goal_count"], 0)
        self.assertEqual(details["boxes_on_goal"], 0)
        self.assertEqual(details["hint"], "")
        self.assertEqual(details["last_action"], "")
        self.assertIn("summary", details)

    def test_scene_details_never_leak_private_fields(self):
        details = self.game.scene_details(self.game.public(self.data))
        encoded = json.dumps(details, ensure_ascii=False)
        for word in ('"history"', '"solution"', '"answer"', '"levels"', '"levels"'):
            self.assertNotIn(word, encoded)
        self.assertEqual(set(details),
                         {"summary", "progress", "level", "total_levels", "level_name", "moves",
                          "pushes", "total_moves", "total_pushes", "boxes_on_goal", "goal_count",
                          "levels_cleared", "level_complete", "status", "outcome", "last_action",
                          "hint"})


if __name__ == "__main__":
    unittest.main()
