"""Rules, path geometry, records, pause hooks and public-view safety for 连连看."""

import copy
import heapq
import json
import random
import re
import sys
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together import link_game as link_rules
from astrbot_plugin_play_together.game_api import PUZZLE_GAMES, Game, Turn
from astrbot_plugin_play_together.link_game import (
    DEFAULT_DIFFICULTY,
    DIFFICULTIES,
    DIFFICULTY_ORDER,
    MAX_BEST_TIME,
    MAX_PAYLOAD,
    MIN_BEST_TIME,
    STATUSES,
    SYMBOLS,
    SYMBOL_SET,
    LinkMatchGame,
    difficulty_name,
    find_pairs,
    has_connectable_pair,
    parse_level,
    parse_move,
    path,
    position,
    resolve_difficulty,
    spec_for,
    turn_count,
)

# ---------------------------------------------------------------------------
# Contract constants
# ---------------------------------------------------------------------------
REQUIRED_ALIASES = {"连连看", "link", "linkmatch", "link match", "配对消消乐", "消消看"}
PUBLIC_KEYS = {
    "rows", "cols", "difficulty", "difficulty_name", "difficulties", "grid",
    "remaining", "total_pairs", "pairs_left", "matched_pairs", "moves", "elapsed",
    "started", "started_at", "selected", "hint", "last_event", "status", "finished",
    "outcome", "best_time", "best_times", "new_best", "shuffle_count",
    "auto_shuffle_count",
}
DIFFICULTY_KEYS = {"id", "name", "rows", "cols", "total_pairs", "best_time"}
EVENT_KEYS = {"seq", "type", "coordinates", "path", "turns", "symbol", "symbols",
              "reason", "new_best", "shuffle_count", "auto_shuffle_count", "moved",
              "difficulty"}
PRIVATE_KEYS = {
    "event_seq", "hint_count", "paused_at", "ended_at", "rng", "random", "seed",
    "solutions", "shuffle_log", "last_shuffle", "initial_grid", "answer",
}
NO_RECORDS = {"easy": None, "classic": None}

# A 6x6 fixture: 春 at (2,1)/(2,3) is walled in; 兰 and 竹 at the bottom are free pairs.
WALLED_TILES = [
    (1, 1, "夏"), (1, 2, "秋"), (1, 3, "冬"),
    (2, 1, "春"), (2, 2, "梅"), (2, 3, "春"),
    (3, 1, "冬"), (3, 2, "夏"), (3, 3, "秋"),
    (0, 0, "梅"),
    (5, 0, "兰"), (5, 1, "兰"),
    (5, 3, "竹"), (5, 4, "竹"),
]

# A 6x6 fixture with only 春(0,0)/(0,1) plus a deadlocked 2x2 block of 夏/秋.
DEADLOCK_TILES = [
    (0, 0, "春"), (0, 1, "春"),
    (3, 3, "夏"), (3, 4, "秋"),
    (4, 3, "秋"), (4, 4, "夏"),
]

# A 5x5 fixture with only the four deadlocked tiles.
BARE_DEADLOCK_TILES = [
    (3, 3, "夏"), (3, 4, "秋"),
    (4, 3, "秋"), (4, 4, "夏"),
]


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------
class FakeClock:
    """Deterministic epoch-seconds clock; also serves as ``game._clock``."""

    def __init__(self, now=1000.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)
        return self.now


class ShuffleProbe:
    """Wraps a real rng and counts how often the rules ask for randomness."""

    def __init__(self, seed=5):
        self._rng = random.Random(seed)
        self.calls = 0

    def shuffle(self, items):
        self.calls += 1
        self._rng.shuffle(items)


class NoopRng:
    """Pathological rng that never changes the order of a list."""

    def __init__(self):
        self.calls = 0

    def shuffle(self, items):
        self.calls += 1


class ReverseRng:
    """Pathological rng that always reverses whatever it is given."""

    def __init__(self):
        self.calls = 0

    def shuffle(self, items):
        self.calls += 1
        items.reverse()


# ---------------------------------------------------------------------------
# Independent geometry oracle + validators
# ---------------------------------------------------------------------------
def oracle_has_path(a, b, grid):
    """Independent brute-force search: Dijkstra over (cell, direction, turns).

    Works on a padded board just like the rules, but makes no assumptions
    about *which* corner shapes to try, so it can cross-check :func:`path`.
    """
    rows, cols = len(grid), len(grid[0])
    height, width = rows + 2, cols + 2
    occupied = {(r + 1, c + 1) for r in range(rows) for c in range(cols) if grid[r][c]}
    start = (a[0] + 1, a[1] + 1)
    target = (b[0] + 1, b[1] + 1)
    if start == target or start not in occupied or target not in occupied:
        return False
    infinity = 99
    best = {}
    heap = [(0, start, None)]
    while heap:
        turns, cell, direction = heapq.heappop(heap)
        if cell == target:
            return True
        state = (cell, direction)
        if best.get(state, infinity) < turns:
            continue
        best[state] = turns
        for index, (dr, dc) in enumerate(((1, 0), (-1, 0), (0, 1), (0, -1))):
            next_turns = turns + (1 if direction is not None and index != direction else 0)
            if next_turns > 2:
                continue
            nr, nc = cell[0] + dr, cell[1] + dc
            if not (0 <= nr < height and 0 <= nc < width):
                continue
            if (nr, nc) != target and (nr, nc) in occupied:
                continue
            key = ((nr, nc), index)
            if next_turns < best.get(key, infinity):
                best[key] = next_turns
                heapq.heappush(heap, (next_turns, (nr, nc), index))
    return False


def validate_path(testcase, points, grid, a, b):
    """Assert that *points* is a legal <=2-turn route from *a* to *b* on *grid*."""
    rows, cols = len(grid), len(grid[0])
    testcase.assertIsInstance(points, (list, tuple))
    testcase.assertIn(len(points), (2, 3, 4), points)
    testcase.assertEqual(tuple(points[0]), tuple(a))
    testcase.assertEqual(tuple(points[-1]), tuple(b))
    for point in points:
        testcase.assertEqual(len(point), 2)
        row, col = point
        testcase.assertIs(type(row), int)
        testcase.assertIs(type(col), int)
        testcase.assertTrue(-1 <= row <= rows and -1 <= col <= cols, point)
    for index, (first, second) in enumerate(zip(points, points[1:])):
        testcase.assertEqual(tuple(first), tuple(first))
        testcase.assertNotEqual(tuple(first), tuple(second), "consecutive duplicates")
        r1, c1 = first
        r2, c2 = second
        if r1 == r2:
            testcase.assertTrue(c1 != c2, (first, second))
            for col in range(min(c1, c2) + 1, max(c1, c2)):
                if 0 <= r1 < rows and 0 <= col < cols:
                    testcase.assertEqual(grid[r1][col], 0,
                                         f"path crosses a tile at {(r1, col)}")
        elif c1 == c2:
            for row in range(min(r1, r2) + 1, max(r1, r2)):
                if 0 <= row < rows and 0 <= c1 < cols:
                    testcase.assertEqual(grid[row][c1], 0,
                                         f"path crosses a tile at {(row, c1)}")
        else:
            testcase.fail(f"segment {first} -> {second} is not orthogonal")
        if 0 < index < len(points) - 2:
            # Intermediate waypoints are corners: they must not be tiles.
            for cor_row, cor_col in (first, second):
                if 0 <= cor_row < rows and 0 <= cor_col < cols:
                    testcase.assertEqual(grid[cor_row][cor_col], 0,
                                         f"corner {(cor_row, cor_col)} sits on a tile")
    turns = turn_count(points)
    testcase.assertLessEqual(turns, 2)
    testcase.assertEqual(turns, len(points) - 2)
    return turns


def board_from_pins(pins, difficulty="classic"):
    """Build a full board from ``{(row, col): symbol}`` using every symbol copy."""
    spec = DIFFICULTIES[difficulty]
    rows, cols = spec["rows"], spec["cols"]
    pool = [symbol for symbol in SYMBOLS[:spec["symbols"]] for _ in range(spec["copies"])]
    grid = [[0] * cols for _ in range(rows)]
    for (row, col), symbol in pins.items():
        assert grid[row][col] == 0, (row, col)
        grid[row][col] = symbol
        pool.remove(symbol)
    free = [(row, col) for row in range(rows) for col in range(cols) if grid[row][col] == 0]
    assert len(free) == len(pool), (len(free), len(pool))
    for (row, col), symbol in zip(free, pool):
        grid[row][col] = symbol
    return grid


# ---------------------------------------------------------------------------
# Shared base
# ---------------------------------------------------------------------------
class LinkMatchCase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = LinkMatchGame(clock=self.clock)
        self.rng = random.Random(20251222)

    # ------------------------------------------------------------------ helpers
    def fresh(self, difficulty=DEFAULT_DIFFICULTY, seed=7):
        if difficulty == DEFAULT_DIFFICULTY:
            return self.game.start({}, random.Random(seed))
        return self.game.restart({}, random.Random(seed), {"difficulty": difficulty})

    def state_from_grid(self, grid, difficulty="classic", **overrides):
        """Return a structurally valid rule state from an explicit grid."""
        spec = DIFFICULTIES[difficulty]
        self.assertEqual(len(grid), spec["rows"])
        self.assertTrue(all(len(row) == spec["cols"] for row in grid))
        data = self.game.restart({}, random.Random(99), {"difficulty": difficulty})
        data["grid"] = [list(row) for row in grid]
        count = sum(1 for row in grid for cell in row if cell)
        data["remaining"] = count
        data["pairs_left"] = count // 2
        data["matched_pairs"] = spec["rows"] * spec["cols"] // 2 - count // 2
        data["moves"] = 0
        data["selected"] = None
        data["hint"] = None
        data["hint_count"] = 0
        data["started_at"] = None
        data["status"] = "playing"
        data["event_seq"] = 0
        data["last_event"] = {"seq": 0, "type": "start"}
        data["shuffle_count"] = 0
        data["auto_shuffle_count"] = 0
        data["new_best"] = False
        data.update(overrides)
        self.assertTrue(self.game._data_ok(data), "fixture must be a valid rule state")
        return data

    def tiles(self, items, difficulty="easy", **overrides):
        spec = DIFFICULTIES[difficulty]
        grid = [[0] * spec["cols"] for _ in range(spec["rows"])]
        for row, col, symbol in items:
            self.assertEqual(grid[row][col], 0)
            grid[row][col] = symbol
        return self.state_from_grid(grid, difficulty, **overrides)

    def play(self, data, payload, rng=None, game=None):
        game = game or self.game
        text = payload if isinstance(payload, str) else json.dumps(payload)
        return game.advance(data, text, rng if rng is not None else self.rng)

    def pick(self, data, row, col, rng=None, game=None):
        return self.play(data, {"action": "pick", "row": row, "col": col}, rng=rng, game=game)

    def concede(self, data, game=None):
        return (game or self.game).concede(data)

    def play_pair(self, data, pair, game=None, clock=None, seconds=0.0):
        game = game or self.game
        (r1, c1), (r2, c2) = pair["coordinates"]
        first = self.pick(data, r1, c1, game=game)
        self.assertFalse(first.finished, "the first pick of a pair cannot finish")
        if seconds and clock is not None:
            clock.advance(seconds)
        second = self.pick(data, r2, c2, game=game)
        return first, second

    def finish(self, data, game=None):
        """Remove connectable pairs until the board is won; clock untouched."""
        game = game or self.game
        last = None
        guard = 0
        while data["status"] == "playing":
            guard += 1
            self.assertLess(guard, 500, "solver did not terminate")
            pairs = find_pairs(data["grid"])
            self.assertTrue(pairs, "a playing board must always have a connectable pair")
            last = self.play_pair(data, pairs[0], game=game)[1]
        return last

    def win_after(self, data, seconds, game=None, clock=None):
        """Solve down to the last pair, set the clock, then win."""
        game = game or self.game
        clock = clock or self.clock
        guard = 0
        while data["remaining"] > 2:
            guard += 1
            self.assertLess(guard, 500, "solver did not terminate")
            pairs = find_pairs(data["grid"])
            self.assertTrue(pairs)
            self.play_pair(data, pairs[0], game=game, clock=clock)
        pair = find_pairs(data["grid"])[0]
        self.assertIsNotNone(data["started_at"])
        clock.now = float(data["started_at"]) + float(seconds)
        return self.play_pair(data, pair, game=game, clock=clock)[1]

# ===========================================================================
# 1. Path algorithm
# ===========================================================================
class PathAlgorithmTests(unittest.TestCase):
    def test_straight_line_horizontal_zero_turns(self):
        grid = [[0] * 5 for _ in range(3)]
        grid[1][1] = "春"
        grid[1][4] = "春"
        points = path((1, 1), (1, 4), grid)
        self.assertEqual(points, [(1, 1), (1, 4)])
        self.assertEqual(turn_count(points), 0)

    def test_straight_line_vertical_zero_turns(self):
        grid = [[0] * 4 for _ in range(5)]
        grid[0][2] = "夏"
        grid[4][2] = "夏"
        points = path((0, 2), (4, 2), grid)
        self.assertEqual(points, [(0, 2), (4, 2)])
        self.assertEqual(turn_count(points), 0)

    def test_adjacent_tiles_connect_with_zero_turns(self):
        grid = [["春", "春", 0], [0, 0, 0], [0, 0, 0]]
        for a, b in (((0, 0), (0, 1)), ((0, 1), (0, 0))):
            points = path(a, b, grid)
            validate_path(self, points, grid, a, b)
            self.assertEqual(len(points), 2)

    def test_direct_line_does_not_pass_through_a_tile(self):
        grid = [[0] * 4 for _ in range(3)]
        grid[1][0] = "春"
        grid[1][2] = "夏"
        grid[1][3] = "春"
        # Straight blocked: route over the top row (2 turns) is still legal.
        points = path((1, 0), (1, 3), grid)
        validate_path(self, points, grid, (1, 0), (1, 3))
        self.assertEqual(turn_count(points), 2)
        self.assertNotIn((1, 2), points)
        self.assertNotIn((1, 1), points)

    def test_one_turn_uses_the_first_empty_corner(self):
        grid = [[0] * 5 for _ in range(5)]
        grid[1][1] = "春"
        grid[3][3] = "春"
        points = path((1, 1), (3, 3), grid)
        validate_path(self, points, grid, (1, 1), (3, 3))
        self.assertEqual(points, [(1, 1), (1, 3), (3, 3)])
        self.assertEqual(turn_count(points), 1)

    def test_one_turn_falls_back_to_the_other_corner(self):
        grid = [[0] * 5 for _ in range(5)]
        grid[1][1] = "春"
        grid[3][3] = "春"
        grid[1][3] = "夏"  # blocks the (row_a, col_b) corner
        grid[2][4] = "夏"  # parity only; unrelated to the route
        points = path((1, 1), (3, 3), grid)
        validate_path(self, points, grid, (1, 1), (3, 3))
        self.assertEqual(points, [(1, 1), (3, 1), (3, 3)])
        self.assertEqual(turn_count(points), 1)

    def test_two_turns_around_a_blocker(self):
        grid = [[0] * 5 for _ in range(4)]
        grid[2][1] = "春"
        grid[2][2] = "夏"
        grid[2][3] = "春"
        points = path((2, 1), (2, 3), grid)
        validate_path(self, points, grid, (2, 1), (2, 3))
        self.assertEqual(turn_count(points), 2)
        self.assertEqual(len(points), 4)
        self.assertEqual(points[0], (2, 1))
        self.assertEqual(points[-1], (2, 3))
        # shortest 2-turn detour goes one row up (or down): length 4
        self.assertEqual(points, [(2, 1), (1, 1), (1, 3), (2, 3)])

    def test_three_turns_around_two_staggered_blockers_is_rejected(self):
        grid = [[0] * 5 for _ in range(5)]
        grid[2][1] = "春"
        grid[2][2] = "夏"
        grid[2][3] = "春"
        grid[1][1] = "秋"  # blocks the direct upward detour
        grid[3][3] = "秋"  # blocks the direct downward detour
        grid[3][2] = "梅"  # blocks the middle column below
        grid[1][2] = "梅"  # blocks the middle column above
        self.assertIsNone(path((2, 1), (2, 3), grid))

    def test_matching_and_mismatched_symbols_are_not_checked_by_path(self):
        grid = [[0] * 4 for _ in range(3)]
        grid[0][0] = "春"
        grid[0][2] = "夏"
        points = path((0, 0), (0, 2), grid)
        validate_path(self, points, grid, (0, 0), (0, 2))
        self.assertEqual(points, [(0, 0), (0, 2)])

    def test_full_board_top_row_pair_uses_outer_top_border(self):
        grid = board_from_pins({(0, 0): "春", (0, 7): "春"})
        points = path((0, 0), (0, 7), grid)
        validate_path(self, points, grid, (0, 0), (0, 7))
        self.assertEqual(points, [(0, 0), (-1, 0), (-1, 7), (0, 7)])
        self.assertEqual(turn_count(points), 2)

    def test_full_board_bottom_row_pair_uses_outer_bottom_border(self):
        grid = board_from_pins({(7, 0): "夏", (7, 7): "夏"})
        points = path((7, 0), (7, 7), grid)
        validate_path(self, points, grid, (7, 0), (7, 7))
        self.assertEqual(points, [(7, 0), (8, 0), (8, 7), (7, 7)])
        self.assertEqual(turn_count(points), 2)

    def test_full_board_left_column_pair_uses_outer_left_border(self):
        grid = board_from_pins({(0, 0): "秋", (7, 0): "秋"})
        points = path((0, 0), (7, 0), grid)
        validate_path(self, points, grid, (0, 0), (7, 0))
        self.assertEqual(points, [(0, 0), (0, -1), (7, -1), (7, 0)])
        self.assertEqual(turn_count(points), 2)

    def test_full_board_right_column_pair_uses_outer_right_border(self):
        grid = board_from_pins({(0, 7): "冬", (7, 7): "冬"})
        points = path((0, 7), (7, 7), grid)
        validate_path(self, points, grid, (0, 7), (7, 7))
        self.assertEqual(points, [(0, 7), (0, 8), (7, 8), (7, 7)])
        self.assertEqual(turn_count(points), 2)

    def test_enclosed_pair_cannot_escape(self):
        grid = [
            [0, 0, 0, 0, 0],
            [0, "夏", "秋", "冬", 0],
            [0, "春", "梅", "春", 0],
            [0, "冬", "夏", "秋", 0],
            [0, 0, 0, 0, 0],
        ]
        self.assertIsNone(path((2, 1), (2, 3), grid))
        self.assertFalse(oracle_has_path((2, 1), (2, 3), grid))

    def test_corner_tiles_connect_through_the_corner_of_the_ring(self):
        grid = board_from_pins({(0, 0): "春", (7, 0): "春"})  # full 8x8
        points = path((0, 0), (7, 0), grid)
        validate_path(self, points, grid, (0, 0), (7, 0))
        self.assertIn((0, -1), points)
        self.assertIn((7, -1), points)

    def test_same_endpoint_returns_none(self):
        grid = [["春", 0], [0, 0]]
        self.assertIsNone(path((0, 0), (0, 0), grid))

    def test_empty_endpoint_returns_none(self):
        grid = [[0, 0, 0], [0, 0, 0]]
        self.assertIsNone(path((0, 0), (0, 2), grid))
        grid = [["春", 0, 0], [0, 0, 0]]
        self.assertIsNone(path((0, 0), (0, 2), grid))

    def test_out_of_bounds_endpoint_returns_none(self):
        grid = [["春", 0], [0, "春"]]
        for a, b in (((-1, 0), (1, 1)), ((0, 0), (2, 1)), ((0, 0), (0, -1)),
                     ((0, 0), (0, 2)), ((0, 2), (1, 1))):
            self.assertIsNone(path(a, b, grid), (a, b))

    def test_bad_coordinates_are_rejected_without_raising(self):
        grid = [["春", 0], [0, "春"]]
        for bad in ((0,), (0, 1, 2), (True, 1), (1, True), (0.0, 1), (0, 1.0),
                    ("0", 1), (None, 0), [0, None], "01", 5, None, {"row": 0}):
            self.assertIsNone(path(bad, (1, 1), grid), repr(bad))
            self.assertIsNone(path((0, 0), bad, grid), repr(bad))

    def test_malformed_grids_return_none(self):
        self.assertIsNone(path((0, 0), (0, 1), []))
        self.assertIsNone(path((0, 0), (0, 1), None))
        self.assertIsNone(path((0, 0), (0, 1), "grid"))
        self.assertIsNone(path((0, 0), (0, 1), [1, 2, 3]))
        self.assertIsNone(path((0, 0), (0, 1), [["春", "春"], ["春"]]))
        self.assertIsNone(path((0, 0), (0, 1), [[0], "x"]))

    def test_none_and_empty_string_are_empty_cells(self):
        grid = [["春", None, "", "春"], [None, None, None, None]]
        points = path((0, 0), (0, 3), grid)
        self.assertEqual(points, [(0, 0), (0, 3)])
        self.assertEqual(turn_count(points), 0)

    def test_real_numbers_and_false_are_empty_cells(self):
        grid = [["春", 0.0, "", "春"]]
        self.assertEqual(path((0, 0), (0, 3), grid), [(0, 0), (0, 3)])
        grid = [["春", False, None, "春"]]
        self.assertEqual(path((0, 0), (0, 3), grid), [(0, 0), (0, 3)])

    def test_turn_count_helper(self):
        self.assertEqual(turn_count([(0, 0), (0, 3)]), 0)
        self.assertEqual(turn_count([(0, 0), (0, 3), (2, 3)]), 1)
        self.assertEqual(turn_count([(0, 0), (0, 3), (2, 3), (2, 5)]), 2)
        self.assertEqual(turn_count([(0, 0), (0, 0), (0, 3)]), 0)
        self.assertEqual(turn_count([(0, 0)]), 0)
        self.assertEqual(turn_count([]), 0)
        self.assertEqual(turn_count([(0, 0), (1, 1)]), 0)

    def test_path_result_has_at_most_two_turns_and_valid_segments(self):
        grid = [
            ["春", 0, "夏", 0, "春"],
            [0, 0, "秋", 0, 0],
            ["夏", "秋", "春", 0, 0],
            [0, 0, 0, 0, 0],
        ]
        for a, b in (((0, 0), (0, 4)), ((0, 0), (2, 2)), ((0, 2), (2, 0)),
                     ((0, 4), (2, 2)), ((2, 0), (2, 2))):
            points = path(a, b, grid)
            if points is not None:
                validate_path(self, points, grid, a, b)

    def test_random_grids_match_independent_oracle(self):
        rng = random.Random(90210)
        checked = 0
        found = 0
        for _ in range(140):
            rows = rng.choice((4, 5, 6))
            cols = rng.choice((4, 5, 6))
            density = rng.choice((0.35, 0.5, 0.65, 0.8))
            grid = [[(rng.choice(SYMBOLS[:6]) if rng.random() < density else 0)
                     for _ in range(cols)] for _ in range(rows)]
            occupied = [(r, c) for r in range(rows) for c in range(cols) if grid[r][c]]
            if len(occupied) < 2:
                continue
            a, b = rng.sample(occupied, 2)
            actual = path(a, b, grid)
            expected = oracle_has_path(a, b, grid)
            self.assertEqual(actual is not None, expected,
                             f"oracle mismatch at {a}->{b} on {grid}")
            checked += 1
            if actual is not None:
                found += 1
                validate_path(self, actual, grid, a, b)
        self.assertGreater(checked, 100)
        self.assertGreater(found, 30)
        self.assertLess(found, checked)


# ===========================================================================
# 2. Board generation, shuffles and helper functions
# ===========================================================================
class BoardGenerationTests(LinkMatchCase):
    def test_classic_board_is_full_with_even_symbol_counts(self):
        data = self.fresh("classic", seed=1)
        self.assertEqual((data["rows"], data["cols"]), (8, 8))
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual(data["remaining"], 64)
        self.assertEqual(data["pairs_left"], 32)
        counts = Counter(cell for row in data["grid"] for cell in row if cell)
        self.assertEqual(set(counts), set(SYMBOLS))
        self.assertTrue(all(count == 4 for count in counts.values()), counts)
        self.assertTrue(all(count % 2 == 0 for count in counts.values()))
        self.assertEqual(sum(counts.values()), 64)

    def test_easy_board_is_full_with_even_symbol_counts(self):
        data = self.fresh("easy", seed=1)
        self.assertEqual((data["rows"], data["cols"]), (6, 6))
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(data["remaining"], 36)
        self.assertEqual(data["pairs_left"], 18)
        counts = Counter(cell for row in data["grid"] for cell in row if cell)
        self.assertEqual(set(counts), set(SYMBOLS[:9]))
        self.assertTrue(all(count == 4 for count in counts.values()), counts)
        self.assertTrue(all(count % 2 == 0 for count in counts.values()))

    def test_start_defaults_to_classic_and_reads_no_config(self):
        data = self.game.start({"difficulty": "easy", "rows": 3}, random.Random(1))
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual((data["rows"], data["cols"]), (8, 8))

    def test_same_seed_same_board_and_different_seed_different_board(self):
        first = self.fresh("classic", seed=11)["grid"]
        again = self.fresh("classic", seed=11)["grid"]
        other = self.fresh("classic", seed=12)["grid"]
        self.assertEqual(first, again)
        self.assertNotEqual(first, other)

    def test_dealing_uses_the_injected_rng(self):
        probe = ShuffleProbe(seed=3)
        data = self.game.start({}, probe)
        self.assertGreaterEqual(probe.calls, 1)
        self.assertEqual(len(data["grid"]), 8)

    def test_every_initial_board_has_a_connectable_pair(self):
        for seed in range(24):
            for difficulty in DIFFICULTY_ORDER:
                data = self.fresh(difficulty, seed=seed)
                pairs = find_pairs(data["grid"])
                self.assertTrue(pairs, (difficulty, seed))
                for pair in pairs:
                    validate_path(self, pair["path"], data["grid"], *pair["coordinates"])

    def test_fresh_state_starts_playing_with_empty_records(self):
        data = self.fresh("classic", seed=4)
        self.assertEqual(data["status"], "playing")
        self.assertIsNone(data["started_at"])
        self.assertIsNone(data["selected"])
        self.assertIsNone(data["hint"])
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["matched_pairs"], 0)
        self.assertEqual(data["shuffle_count"], 0)
        self.assertEqual(data["auto_shuffle_count"], 0)
        self.assertEqual(data["best_times"], NO_RECORDS)
        self.assertEqual(data["last_event"], {"seq": 0, "type": "start"})

    def test_symbols_are_single_clear_characters(self):
        self.assertEqual(len(SYMBOLS), 16)
        self.assertEqual(len(set(SYMBOLS)), 16)
        for symbol in SYMBOLS:
            self.assertEqual(len(symbol), 1)
            self.assertNotIn(symbol.isspace(), (True,))
            self.assertIn(symbol, SYMBOL_SET)

    def test_helpers_resolve_difficulty_and_names(self):
        self.assertEqual(resolve_difficulty("easy"), "easy")
        self.assertEqual(resolve_difficulty("classic"), "classic")
        for bad in (None, "EASY", "normal", 3, ["easy"], True, ""):
            self.assertEqual(resolve_difficulty(bad), DEFAULT_DIFFICULTY)
        self.assertEqual(difficulty_name("easy"), "轻松")
        self.assertEqual(difficulty_name("classic"), "经典")
        self.assertEqual(difficulty_name("nope"), "经典")
        self.assertEqual(spec_for("easy")["rows"], 6)
        self.assertEqual(spec_for("nope")["rows"], 8)

    def test_symbol_pool_is_even_and_matches_board_size(self):
        for difficulty, spec in DIFFICULTIES.items():
            pool = link_rules._symbol_pool(difficulty)
            self.assertEqual(len(pool), spec["rows"] * spec["cols"])
            counts = Counter(pool)
            self.assertTrue(all(count % 2 == 0 for count in counts.values()))
            self.assertEqual(len(counts), spec["symbols"])

    def test_position_helper_is_one_based(self):
        self.assertEqual(position(0, 0), "第 1 行第 1 列")
        self.assertEqual(position(7, 6), "第 8 行第 7 列")


class ShuffleUnitTests(LinkMatchCase):
    def test_shuffle_until_playable_fixes_a_deadlock_and_keeps_counts(self):
        grid = [[0] * 6 for _ in range(6)]
        for row, col, symbol in BARE_DEADLOCK_TILES:
            grid[row][col] = symbol
        self.assertFalse(has_connectable_pair(grid))
        before = Counter(cell for row in grid for cell in row if cell)
        cells = [(r, c) for r in range(6) for c in range(6) if grid[r][c]]
        changed = link_rules._shuffle_until_playable(grid, random.Random(4))
        self.assertTrue(has_connectable_pair(grid))
        self.assertEqual(Counter(cell for row in grid for cell in row if cell), before)
        self.assertEqual([(r, c) for r in range(6) for c in range(6) if grid[r][c]], cells)
        self.assertIsInstance(changed, int)

    def test_shuffle_until_playable_is_not_relying_on_a_lucky_rng(self):
        for rng in (NoopRng(), ReverseRng()):
            grid = board_from_pins({(0, 0): "春", (0, 7): "春"}, difficulty="classic")
            # Fill nearly everything so only the forced construction works.
            for r in range(8):
                for c in range(8):
                    if (r, c) not in ((0, 0), (0, 7)):
                        grid[r][c] = 0
            grid[0][0] = "春"
            grid[0][7] = "春"
            grid[1][1] = "夏"
            grid[1][2] = "夏"
            grid[2][2] = "秋"
            grid[2][3] = "秋"
            before = Counter(cell for row in grid for cell in row if cell)
            link_rules._shuffle_until_playable(grid, rng)
            self.assertTrue(has_connectable_pair(grid), type(rng).__name__)
            self.assertEqual(Counter(cell for row in grid for cell in row if cell), before)

    def test_guaranteed_layout_always_makes_a_pair(self):
        for tiles in (BARE_DEADLOCK_TILES, DEADLOCK_TILES):
            grid = [[0] * 6 for _ in range(6)]
            for row, col, symbol in tiles:
                grid[row][col] = symbol
            before = Counter(cell for row in grid for cell in row if cell)
            link_rules._guaranteed_layout(grid, random.Random(1))
            self.assertTrue(has_connectable_pair(grid))
            self.assertEqual(Counter(cell for row in grid for cell in row if cell), before)

    def test_guaranteed_layout_handles_single_column(self):
        grid = [[0] * 6 for _ in range(6)]
        grid[1][2] = "春"
        grid[2][2] = "夏"
        grid[4][2] = "夏"
        grid[5][2] = "春"
        link_rules._guaranteed_layout(grid, NoopRng())
        self.assertTrue(has_connectable_pair(grid))
        counts = Counter(cell for row in grid for cell in row if cell)
        self.assertEqual(counts, Counter({"春": 2, "夏": 2}))
        # the top two tiles of the only occupied column become a matching pair
        self.assertEqual(grid[1][2], "春")
        self.assertEqual(grid[2][2], "春")

    def test_guaranteed_layout_with_only_two_tiles(self):
        grid = [[0] * 6 for _ in range(6)]
        grid[2][2] = "春"
        grid[3][4] = "春"
        link_rules._guaranteed_layout(grid, NoopRng())
        self.assertTrue(has_connectable_pair(grid))
        self.assertEqual(grid[2][2], "春")
        self.assertEqual(grid[3][4], "春")


# ===========================================================================
# 3. Picking, mismatches and removals
# ===========================================================================
class PickAndPairTests(LinkMatchCase):
    def setUp(self):
        super().setUp()
        self.data = self.fresh("classic", seed=21)

    def any_connectable_pair(self, data):
        pairs = find_pairs(data["grid"])
        self.assertTrue(pairs)
        return pairs[0]

    # ---------------------------------------------------------------- selecting
    def test_first_pick_selects_tile_and_starts_clock(self):
        data = self.data
        first_pair = self.any_connectable_pair(data)
        (r, c) = first_pair["coordinates"][0]
        symbol = data["grid"][r][c]
        turn = self.pick(data, r, c)
        self.assertFalse(turn.finished)
        self.assertEqual(data["selected"], {"row": r, "col": c})
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["started_at"], 1000.0)
        self.assertEqual(data["remaining"], 64)
        self.assertEqual(data["last_event"]["type"], "select")
        self.assertEqual(data["last_event"]["coordinates"], [[r, c]])
        self.assertEqual(data["last_event"]["symbol"], symbol)
        self.assertIn(position(r, c), turn.facts)
        self.assertIn("计时开始", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["selected"], {"row": r, "col": c})
        self.assertEqual(view["started_at"], 1000.0)
        self.assertTrue(view["started"])

    def test_pick_accepts_top_level_row_col_and_json_string(self):
        data = self.data
        pair = self.any_connectable_pair(data)
        (r1, c1), (r2, c2) = pair["coordinates"]
        self.play(data, {"row": r1, "col": c1})
        self.assertEqual(data["selected"], {"row": r1, "col": c1})
        self.play(data, '{"row": %d, "col": %d}' % (r2, c2))
        self.assertEqual(data["remaining"], 62)
        self.assertIsNone(data["selected"])

    def test_repicking_same_tile_cancels_selection_without_a_move(self):
        data = self.data
        r, c = self.any_connectable_pair(data)["coordinates"][0]
        self.pick(data, r, c)
        turn = self.pick(data, r, c)
        self.assertEqual(data["selected"], None)
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["remaining"], 64)
        self.assertEqual(data["last_event"]["type"], "deselect")
        self.assertTrue(data["last_event"]["seq"] > 0)
        self.assertIn("取消", turn.facts)

    def test_mismatch_replaces_selection_and_counts_one_move(self):
        data = self.data
        grid = data["grid"]
        r1, c1 = 0, 0
        r2, c2 = next((r, c) for r in range(8) for c in range(8) if grid[r][c] != grid[r1][c1])
        self.pick(data, r1, c1)
        turn = self.pick(data, r2, c2)
        self.assertFalse(turn.finished)
        self.assertEqual(data["moves"], 1)
        self.assertEqual(data["selected"], {"row": r2, "col": c2})
        self.assertEqual(data["remaining"], 64)
        self.assertEqual(grid[r1][c1], data["grid"][r1][c1])
        self.assertNotEqual(grid[r1][c1], 0)
        event = data["last_event"]
        self.assertEqual(event["type"], "mismatch")
        self.assertEqual(event["reason"], "different")
        self.assertEqual(event["coordinates"], [[r1, c1], [r2, c2]])
        self.assertEqual(event["symbols"], [grid[r1][c1], grid[r2][c2]])
        view = self.game.public(data)
        self.assertEqual(view["selected"], {"row": r2, "col": c2})
        self.assertEqual(view["moves"], 1)
        self.assertEqual(view["last_event"], event)
        self.assertIn("图案不同", turn.facts)

    def test_blocked_same_symbols_do_not_remove_and_reselect(self):
        data = self.tiles(WALLED_TILES)
        self.assertIsNone(path((2, 1), (2, 3), data["grid"]))
        self.pick(data, 2, 1)
        turn = self.pick(data, 2, 3)
        self.assertFalse(turn.finished)
        self.assertEqual(data["remaining"], 14)
        self.assertEqual(data["moves"], 1)
        self.assertEqual(data["selected"], {"row": 2, "col": 3})
        self.assertEqual(data["last_event"]["type"], "mismatch")
        self.assertEqual(data["last_event"]["reason"], "blocked")
        self.assertEqual(data["last_event"]["symbols"], ["春", "春"])
        self.assertEqual(data["grid"][2][1], "春")
        self.assertEqual(data["grid"][2][3], "春")
        self.assertEqual(self.game.public(data)["last_event"]["reason"], "blocked")
        self.assertIn("找不到", turn.facts)

    def test_matching_connectable_pair_is_removed(self):
        data = self.tiles(WALLED_TILES)
        pair = next(p for p in find_pairs(data["grid"]) if p["symbol"] == "兰")
        (r1, c1), (r2, c2) = pair["coordinates"]
        matched_before = data["matched_pairs"]
        self.pick(data, r1, c1)
        turn = self.pick(data, r2, c2)
        self.assertFalse(turn.finished)
        self.assertEqual(data["grid"][r1][c1], 0)
        self.assertEqual(data["grid"][r2][c2], 0)
        self.assertEqual(data["remaining"], 12)
        self.assertEqual(data["pairs_left"], 6)
        self.assertEqual(data["matched_pairs"], matched_before + 1)
        self.assertEqual(data["matched_pairs"], 12)
        self.assertEqual(data["moves"], 1)
        self.assertIsNone(data["selected"])
        event = data["last_event"]
        self.assertEqual(event["type"], "remove")
        self.assertEqual(event["coordinates"], [[r1, c1], [r2, c2]])
        self.assertEqual(event["symbol"], "兰")
        self.assertEqual(event["turns"], 0)
        validate_path(self, event["path"], data["grid"], (r1, c1), (r2, c2))
        view = self.game.public(data)
        self.assertEqual(view["remaining"], 12)
        self.assertEqual(view["pairs_left"], 6)
        self.assertEqual(view["matched_pairs"], 12)
        self.assertEqual(view["moves"], 1)
        self.assertEqual(view["last_event"]["path"], event["path"])
        self.assertIn("消去", turn.facts)

    def test_removal_with_one_turn_reports_turns_and_path(self):
        data = self.tiles([
            (1, 1, "春"), (3, 3, "春"),
            (5, 4, "夏"), (5, 5, "夏"),
        ])
        self.pick(data, 1, 1)
        self.pick(data, 3, 3)
        event = data["last_event"]
        self.assertEqual(event["type"], "remove")
        self.assertEqual(event["turns"], 1)
        self.assertEqual(event["path"], [[1, 1], [1, 3], [3, 3]])
        validate_path(self, event["path"], data["grid"], (1, 1), (3, 3))
        self.assertEqual(data["remaining"], 2)

    def test_removal_with_two_turns_reports_path(self):
        data = self.tiles([
            (2, 1, "春"), (2, 2, "夏"), (2, 3, "春"), (5, 5, "夏"),
        ])
        self.pick(data, 2, 1)
        self.pick(data, 2, 3)
        event = data["last_event"]
        self.assertEqual(event["type"], "remove")
        self.assertEqual(event["turns"], 2)
        self.assertEqual(event["path"], [[2, 1], [1, 1], [1, 3], [2, 3]])
        validate_path(self, event["path"], data["grid"], (2, 1), (2, 3))

    def test_full_board_removal_through_outer_border_returns_border_points(self):
        pins = {
            (0, 1): "春", (0, 6): "春",
            (7, 1): "夏", (7, 6): "夏",
            (1, 0): "秋", (6, 0): "秋",
            (1, 7): "冬", (6, 7): "冬",
        }
        data = self.state_from_grid(board_from_pins(pins))
        expectations = [
            ((0, 1), (0, 6), 0, [[0, 1], [-1, 1], [-1, 6], [0, 6]]),
            ((7, 1), (7, 6), 8, [[7, 1], [8, 1], [8, 6], [7, 6]]),
            ((1, 0), (6, 0), -1, [[1, 0], [1, -1], [6, -1], [6, 0]]),
            ((1, 7), (6, 7), 8, [[1, 7], [1, 8], [6, 8], [6, 7]]),
        ]
        for first, second, border, expected in expectations:
            self.assertEqual(path(first, second, data["grid"]), [tuple(p) for p in expected])
            self.pick(data, *first)
            self.pick(data, *second)
            event = data["last_event"]
            self.assertEqual(event["type"], "remove", (first, second))
            self.assertEqual(event["path"], expected, (first, second))
            self.assertEqual(event["turns"], 2)
        self.assertEqual(data["remaining"], 56)

    def test_pick_on_empty_cell_is_a_harmless_noop(self):
        data = self.tiles([(0, 0, "春"), (0, 1, "春")])
        snapshot = copy.deepcopy(data)
        turn = self.pick(data, 4, 4)
        self.assertEqual(data, snapshot)
        self.assertIn("空", turn.facts)
        self.assertFalse(turn.finished)

    def test_pick_on_empty_cell_after_selection_keeps_selection(self):
        data = self.tiles([(0, 0, "春"), (0, 1, "春"), (5, 5, "夏"), (5, 4, "夏")])
        self.pick(data, 0, 0)
        snapshot = copy.deepcopy(data)
        turn = self.pick(data, 3, 3)
        self.assertEqual(data, snapshot)
        self.assertIn("空", turn.facts)
        self.assertEqual(data["selected"], {"row": 0, "col": 0})
        self.assertEqual(data["moves"], 0)

    def test_invalid_payloads_leave_rule_state_untouched_and_use_no_rng(self):
        data = self.data
        self.pick(data, 0, 0)
        snapshot = copy.deepcopy(data)
        probe = ShuffleProbe(seed=8)
        bad_payloads = [
            "", "   ", "abc", "{}", "[]", "null", "true", "123", '"pick"',
            "{", '{"action":"pick","row":0,"col":1} trailing', '{"row":0,"col":1,}',
            "[" * 100 + "]" * 100,
            {"action": "pick"}, {"action": "pick", "row": 0}, {"action": "pick", "col": 1},
            {"row": 0}, {"col": 1}, {},
            {"action": "pick", "row": -1, "col": 0},
            {"action": "pick", "row": 8, "col": 0},
            {"action": "pick", "row": 0, "col": 8},
            {"action": "pick", "row": 99, "col": 99},
            {"action": "pick", "row": True, "col": 1},
            {"action": "pick", "row": 1, "col": False},
            {"action": "pick", "row": 1.0, "col": 1},
            {"action": "pick", "row": "1", "col": 1},
            {"action": "pick", "row": 1, "col": 1.0},
            {"action": "pick", "row": None, "col": 1},
            {"action": "pick", "row": [1], "col": 1},
            {"action": "pick", "row": 1, "col": 1, "extra": 1},
            {"action": "pick", "row": 1, "col": 1, "type": "pick"},
            {"action": "jump", "row": 1, "col": 1},
            {"action": "pick ", "row": 1, "col": 1},
            {"action": "PICK", "row": 1, "col": 1},
            {"action": None, "row": 1, "col": 1},
            {"action": 1, "row": 1, "col": 1},
            {"action": "shuffle", "row": 1},
            {"action": "shuffle", "extra": True},
            {"action": "hint", "value": "classic"},
            {"action": "level"},
            {"action": "level", "value": "normal"},
            None, True, False, 3, 3.0, [], ["pick"], ["row", 1],
        ]
        for payload in bad_payloads:
            text = payload if isinstance(payload, str) else json.dumps(payload)
            turn = self.game.advance(data, text, probe)
            self.assertFalse(turn.finished, repr(payload))
            self.assertEqual(data, snapshot, repr(payload))
        self.assertEqual(probe.calls, 0)

    def test_oversized_payload_is_rejected(self):
        data = self.data
        snapshot = copy.deepcopy(data)
        text = '{"action":"pick","row":0,"col":0,"pad":"' + "x" * (MAX_PAYLOAD + 10) + '"}'
        self.assertIsNone(parse_move(text))
        self.game.advance(data, text, self.rng)
        self.assertEqual(data, snapshot)

    def test_successful_pick_does_not_touch_rng_when_board_stays_playable(self):
        data = self.tiles([
            (0, 0, "春"), (0, 1, "春"),
            (3, 3, "夏"), (3, 4, "夏"),
            (5, 5, "秋"), (5, 4, "秋"),
        ])
        probe = ShuffleProbe(seed=2)
        self.pick(data, 0, 0, rng=probe)
        self.pick(data, 0, 1, rng=probe)
        self.assertEqual(probe.calls, 0)
        self.assertEqual(data["last_event"]["type"], "remove")

    def test_move_counter_counts_attempts_and_matches(self):
        data = self.tiles(WALLED_TILES)
        self.pick(data, 2, 1)  # select only -> no move yet
        self.assertEqual(data["moves"], 0)
        self.pick(data, 2, 3)  # blocked attempt -> 1, reselects (2, 3)
        self.assertEqual(data["moves"], 1)
        self.pick(data, 2, 3)  # cancel the selection -> no move
        self.assertEqual(data["moves"], 1)
        self.pick(data, 5, 0)  # select 兰 -> no move
        self.assertEqual(data["moves"], 1)
        self.pick(data, 5, 1)  # successful pair -> 2
        self.assertEqual(data["moves"], 2)
        self.assertEqual(data["matched_pairs"], 12)
        self.assertEqual(data["remaining"], 12)
        self.assertEqual(data["pairs_left"], 6)

    def test_event_sequence_is_monotonic(self):
        data = self.tiles(WALLED_TILES)
        self.assertEqual(data["last_event"]["seq"], 0)
        self.pick(data, 5, 0)
        seq_after_select = data["last_event"]["seq"]
        self.assertGreater(seq_after_select, 0)
        self.pick(data, 5, 0)
        self.assertGreater(data["last_event"]["seq"], seq_after_select)
        self.pick(data, 5, 1)
        self.pick(data, 5, 0)
        self.assertGreater(data["last_event"]["seq"], seq_after_select)

    def test_new_selection_after_removal_works(self):
        data = self.tiles(WALLED_TILES)
        self.pick(data, 5, 0)
        self.pick(data, 5, 1)
        self.assertIsNone(data["selected"])
        turn = self.pick(data, 0, 0)
        self.assertFalse(turn.finished)
        self.assertEqual(data["selected"], {"row": 0, "col": 0})
        self.assertEqual(data["moves"], 1)
        self.assertEqual(data["last_event"]["type"], "select")

    def test_public_view_tracks_selection_and_last_event(self):
        data = self.tiles(WALLED_TILES)
        self.pick(data, 2, 1)
        view = self.game.public(data)
        self.assertEqual(view["selected"], {"row": 2, "col": 1})
        self.assertEqual(view["last_event"]["type"], "select")
        self.assertEqual(view["last_event"]["coordinates"], [[2, 1]])
        self.pick(data, 0, 0)
        view = self.game.public(data)
        self.assertEqual(view["selected"], {"row": 0, "col": 0})
        self.assertEqual(view["last_event"]["type"], "mismatch")
        self.assertEqual(view["last_event"]["reason"], "different")
        self.assertEqual(view["moves"], 1)


# ===========================================================================
# 4. Deadlock auto-shuffle and manual shuffle
# ===========================================================================
class AutoShuffleTests(LinkMatchCase):
    def test_auto_shuffle_triggers_when_removal_leaves_no_pair(self):
        data = self.tiles(DEADLOCK_TILES)
        self.assertEqual(set(p["symbol"] for p in find_pairs(data["grid"])), {"春"})
        probe = ShuffleProbe(seed=13)
        self.pick(data, 0, 0, rng=probe)
        turn = self.pick(data, 0, 1, rng=probe)
        self.assertFalse(turn.finished)
        self.assertGreaterEqual(probe.calls, 1)
        self.assertEqual(data["auto_shuffle_count"], 1)
        self.assertEqual(data["shuffle_count"], 0)
        self.assertEqual(data["remaining"], 4)
        self.assertEqual(data["pairs_left"], 2)
        self.assertEqual(data["matched_pairs"], 16)
        self.assertEqual(data["status"], "playing")
        self.assertIsNone(data["selected"])
        event = data["last_event"]
        self.assertEqual(event["type"], "auto_shuffle")
        self.assertEqual(event["coordinates"], [[0, 0], [0, 1]])
        self.assertEqual(event["symbol"], "春")
        self.assertEqual(event["turns"], 0)
        self.assertEqual(event["path"], [[0, 0], [0, 1]])
        self.assertEqual(event["auto_shuffle_count"], 1)
        validate_path(self, event["path"], data["grid"], (0, 0), (0, 1))
        self.assertTrue(has_connectable_pair(data["grid"]))
        self.assertEqual(Counter(c for row in data["grid"] for c in row if c),
                         Counter({"夏": 2, "秋": 2}))
        self.assertEqual([(r, c) for r in range(6) for c in range(6) if data["grid"][r][c]],
                         [(3, 3), (3, 4), (4, 3), (4, 4)])
        self.assertTrue(self.game._data_ok(data))
        self.assertIn("自动重排", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["auto_shuffle_count"], 1)
        self.assertEqual(view["last_event"]["type"], "auto_shuffle")
        self.assertEqual(view["last_event"]["path"], [[0, 0], [0, 1]])
        self.assertEqual(view["last_event"]["auto_shuffle_count"], 1)
        self.assertEqual(view["remaining"], 4)

    def test_game_remains_solvable_after_auto_shuffle(self):
        data = self.tiles(DEADLOCK_TILES)
        self.pick(data, 0, 0, rng=random.Random(1))
        self.pick(data, 0, 1, rng=random.Random(2))
        self.assertEqual(data["auto_shuffle_count"], 1)
        final = self.finish(data)
        self.assertTrue(final.finished)
        self.assertEqual(final.outcome, "puzzle_win")
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["remaining"], 0)
        self.assertEqual(data["moves"], 3)
        self.assertEqual(data["auto_shuffle_count"], 1)
        self.assertEqual(data["best_times"]["classic"], None)
        self.assertEqual(data["best_times"]["easy"], 1)  # 0 elapsed rounds up to 1s
        self.assertEqual(data["last_event"]["type"], "win")

    def test_auto_shuffle_fallback_works_with_hostile_rng(self):
        for rng in (NoopRng(), ReverseRng()):
            data = self.tiles(DEADLOCK_TILES)
            self.pick(data, 0, 0, rng=rng)
            turn = self.pick(data, 0, 1, rng=rng)
            self.assertEqual(data["auto_shuffle_count"], 1)
            self.assertTrue(has_connectable_pair(data["grid"]), type(rng).__name__)
            self.assertEqual(Counter(c for row in data["grid"] for c in row if c),
                             Counter({"夏": 2, "秋": 2}), type(rng).__name__)
            self.assertEqual(sorted((r, c) for r in range(6) for c in range(6) if data["grid"][r][c]),
                             [(3, 3), (3, 4), (4, 3), (4, 4)])
            self.assertTrue(self.game._data_ok(data))
            self.assertIn("自动重排", turn.facts)

    def test_auto_shuffle_count_accumulates(self):
        data = self.tiles(DEADLOCK_TILES, auto_shuffle_count=2)
        self.pick(data, 0, 0, rng=random.Random(1))
        self.pick(data, 0, 1, rng=random.Random(2))
        self.assertEqual(data["auto_shuffle_count"], 3)
        self.assertEqual(self.game.public(data)["auto_shuffle_count"], 3)
        self.assertEqual(data["last_event"]["auto_shuffle_count"], 3)


class ManualShuffleTests(LinkMatchCase):
    def test_manual_shuffle_rearranges_remaining_tiles_and_counts(self):
        data = self.fresh("classic", seed=22)
        before_grid = copy.deepcopy(data["grid"])
        before_counts = Counter(c for row in data["grid"] for c in row if c)
        turn = self.play(data, {"action": "shuffle"}, rng=random.Random(424242))
        self.assertFalse(turn.finished)
        self.assertEqual(data["shuffle_count"], 1)
        self.assertEqual(data["auto_shuffle_count"], 0)
        self.assertNotEqual(data["grid"], before_grid)
        self.assertEqual(Counter(c for row in data["grid"] for c in row if c), before_counts)
        self.assertTrue(has_connectable_pair(data["grid"]))
        self.assertEqual(data["last_event"]["type"], "shuffle")
        self.assertEqual(data["last_event"]["shuffle_count"], 1)
        self.assertIsNone(data["selected"])
        self.assertEqual(data["moves"], 0)
        self.assertIsNone(data["started_at"])
        self.assertEqual(data["elapsed"] if "elapsed" in data else 0, 0)
        view = self.game.public(data)
        self.assertEqual(view["shuffle_count"], 1)
        self.assertEqual(view["elapsed"], 0)
        self.assertFalse(view["started"])
        self.assertIn("重排", turn.facts)

    def test_manual_shuffle_before_start_does_not_start_clock(self):
        data = self.fresh("easy", seed=5)
        self.play(data, {"action": "shuffle"}, rng=random.Random(77))
        self.assertIsNone(data["started_at"])
        self.assertEqual(data["moves"], 0)
        clock_elapsed = self.game.public(data)["elapsed"]
        self.assertEqual(clock_elapsed, 0)

    def test_manual_shuffle_clears_selection_and_hint(self):
        data = self.tiles(DEADLOCK_TILES)
        self.pick(data, 0, 0)  # select 春 and start? no - hint test
        data["hint"] = {"coordinates": [[0, 0], [0, 1]], "symbol": "春", "text": "x"}
        self.play(data, {"action": "shuffle"}, rng=random.Random(3))
        self.assertIsNone(data["selected"])
        self.assertIsNone(data["hint"])
        self.assertEqual(self.game.public(data)["hint"], None)

    def test_manual_shuffle_after_removals_preserves_empties_and_counts(self):
        data = self.fresh("easy", seed=31)
        pairs = find_pairs(data["grid"])
        self.play_pair(data, pairs[0])
        remaining_before = copy.deepcopy(data["grid"])
        symbols_before = Counter(c for row in data["grid"] for c in row if c)
        cells = [(r, c) for r in range(6) for c in range(6) if data["grid"][r][c]]
        self.play(data, {"action": "shuffle"}, rng=random.Random(8))
        self.assertEqual(Counter(c for row in data["grid"] for c in row if c), symbols_before)
        self.assertEqual([(r, c) for r in range(6) for c in range(6) if data["grid"][r][c]], cells)
        self.assertTrue(has_connectable_pair(data["grid"]))
        self.assertEqual(data["remaining"], 34)
        self.assertEqual(data["pairs_left"], 17)
        self.assertEqual(data["matched_pairs"], 1)
        self.assertEqual(data["moves"], 1)
        self.assertIsNotNone(data["started_at"])
        self.assertNotEqual(data["grid"], remaining_before)

    def test_manual_shuffle_hostile_rng_still_yields_a_pair(self):
        data = self.tiles(BARE_DEADLOCK_TILES)
        self.assertFalse(has_connectable_pair(data["grid"]))
        self.play(data, {"action": "shuffle"}, rng=NoopRng())
        self.assertEqual(data["shuffle_count"], 1)
        self.assertTrue(has_connectable_pair(data["grid"]))
        self.assertEqual(Counter(c for row in data["grid"] for c in row if c),
                         Counter({"夏": 2, "秋": 2}))
        self.assertTrue(self.game._data_ok(data))

    def test_manual_shuffle_is_accepted_as_json_string(self):
        data = self.fresh("easy", seed=3)
        self.play(data, '{"action": "shuffle"}', rng=random.Random(1))
        self.assertEqual(data["shuffle_count"], 1)

    def test_repeated_manual_shuffles_increment_count(self):
        data = self.fresh("easy", seed=3)
        for expected in (1, 2, 3):
            self.play(data, {"action": "shuffle"}, rng=random.Random(expected))
            self.assertEqual(data["shuffle_count"], expected)
            self.assertEqual(self.game.public(data)["shuffle_count"], expected)
            self.assertEqual(data["auto_shuffle_count"], 0)
        self.assertEqual(data["moves"], 0)

    def test_manual_shuffle_rejected_after_win_or_stop(self):
        data = self.fresh("easy", seed=9)
        self.finish(data)
        snapshot = copy.deepcopy(data)
        turn = self.play(data, {"action": "shuffle"})
        self.assertEqual(data, snapshot)
        self.assertFalse(turn.finished)
        self.assertIn("全部消完", turn.facts)

        stopped = self.fresh("easy", seed=9)
        self.concede(stopped)
        snapshot = copy.deepcopy(stopped)
        turn = self.play(stopped, {"action": "shuffle"})
        self.assertEqual(stopped, snapshot)
        self.assertFalse(turn.finished)
        self.assertIn("收起来", turn.facts)

    def test_shuffle_with_extra_fields_is_rejected(self):
        data = self.fresh("easy", seed=9)
        snapshot = copy.deepcopy(data)
        for payload in ({"action": "shuffle", "row": 0}, {"action": "shuffle", "value": "easy"},
                        {"action": "shuffle", "force": True}):
            self.play(data, payload)
            self.assertEqual(data, snapshot)


# ===========================================================================
# 5. Hint
# ===========================================================================
class HintTests(LinkMatchCase):
    def test_hint_names_a_real_connectable_pair(self):
        data = self.fresh("classic", seed=33)
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        view = self.game.public(data)
        hint = view["hint"]
        self.assertIsNotNone(hint)
        self.assertEqual(set(hint), {"coordinates", "symbol", "text"})
        first, second = hint["coordinates"]
        self.assertNotEqual(first, second)
        for row, col in (first, second):
            self.assertTrue(0 <= row < 8 and 0 <= col < 8)
            self.assertEqual(data["grid"][row][col], hint["symbol"])
        self.assertIsNotNone(path(tuple(first), tuple(second), data["grid"]))
        self.assertIn(hint["symbol"], hint["text"])
        self.assertIn(position(*first), hint["text"])
        self.assertIn(hint["symbol"], turn.facts)
        self.assertEqual(data["last_event"]["type"], "hint")
        self.assertEqual(data["last_event"]["coordinates"], [first, second])

    def test_hint_does_not_change_board_counters_or_clock(self):
        data = self.fresh("easy", seed=34)
        self.pick(data, *self.first_pair_coords(data)[0])
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        for key in ("grid", "remaining", "pairs_left", "matched_pairs", "moves",
                    "selected", "started_at", "status"):
            self.assertEqual(data[key], before[key], key)
        self.assertIsNotNone(data["hint"])
        self.assertEqual(data["hint_count"], 1)
        self.assertGreater(data["event_seq"], before["event_seq"])
        self.assertEqual(data["last_event"]["seq"], data["event_seq"])
        view = self.game.public(data)
        self.assertEqual(view["hint"], data["hint"])
        self.assertEqual(view["selected"], before["selected"])
        self.assertEqual(view["elapsed"], 0)

    def test_hint_before_first_pick_does_not_start_clock_or_move(self):
        data = self.fresh("classic", seed=35)
        self.game.hint(data)
        self.assertIsNone(data["started_at"])
        self.assertEqual(data["moves"], 0)
        view = self.game.public(data)
        self.assertFalse(view["started"])
        self.assertEqual(view["elapsed"], 0)

    def test_hint_preserves_existing_selection(self):
        data = self.fresh("easy", seed=36)
        r, c = self.first_pair_coords(data)[0]
        self.pick(data, r, c)
        self.game.hint(data)
        self.assertEqual(data["selected"], {"row": r, "col": c})
        self.assertEqual(self.game.public(data)["selected"], {"row": r, "col": c})

    def test_hint_rotates_through_different_pairs(self):
        data = self.fresh("classic", seed=37)
        seen = []
        for _ in range(4):
            self.game.hint(data)
            hint = self.game.public(data)["hint"]
            seen.append(tuple(tuple(point) for point in hint["coordinates"]))
            first, second = hint["coordinates"]
            self.assertIsNotNone(path(tuple(first), tuple(second), data["grid"]))
        self.assertGreater(len(set(seen)), 1)
        self.assertEqual(data["hint_count"], 4)

    def test_hint_is_cleared_by_the_next_legal_pick(self):
        data = self.fresh("classic", seed=38)
        self.game.hint(data)
        self.assertIsNotNone(data["hint"])
        self.pick(data, 0, 0)
        self.assertIsNone(data["hint"])
        self.assertIsNone(self.game.public(data)["hint"])

    def test_hint_is_not_cleared_by_an_invalid_pick(self):
        data = self.fresh("classic", seed=38)
        self.game.hint(data)
        hint = copy.deepcopy(data["hint"])
        self.play(data, {"action": "pick", "row": 99, "col": 0})
        self.assertEqual(data["hint"], hint)

    def test_hint_action_via_move_matches_game_hint(self):
        data = self.fresh("classic", seed=39)
        turn = self.play(data, {"action": "hint"})
        self.assertFalse(turn.finished)
        self.assertIsNotNone(self.game.public(data)["hint"])
        self.assertEqual(data["moves"], 0)
        self.assertIsNone(data["started_at"])
        self.assertEqual(data["last_event"]["type"], "hint")

    def test_hint_after_win_is_rejected_without_mutation(self):
        data = self.fresh("easy", seed=40)
        self.finish(data)
        snapshot = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, snapshot)
        self.assertFalse(turn.finished)
        self.assertIn("全部", turn.facts)

    def test_hint_after_stop_is_rejected_without_mutation(self):
        data = self.fresh("easy", seed=40)
        self.concede(data)
        snapshot = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, snapshot)
        self.assertFalse(turn.finished)
        self.assertIn("收起来", turn.facts)

    def test_hint_on_a_deadlocked_legacy_board_only_returns_advice(self):
        data = self.tiles(BARE_DEADLOCK_TILES)
        snapshot = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, snapshot)
        self.assertFalse(turn.finished)
        self.assertIn("重排", turn.facts)
        self.assertIsNone(self.game.public(data)["hint"])

    def test_hint_on_malformed_data_is_safe(self):
        for bad in (None, [], "x", 3, {}):
            turn = self.game.hint(bad)
            self.assertIsInstance(turn, Turn)
            self.assertFalse(turn.finished)

    def test_hinted_pair_is_actually_removable_by_the_player(self):
        data = self.fresh("classic", seed=41)
        for _ in range(5):
            self.game.hint(data)
            first, second = self.game.public(data)["hint"]["coordinates"]
            before_remaining = data["remaining"]
            self.pick(data, *first)
            self.pick(data, *second)
            self.assertEqual(data["remaining"], before_remaining - 2)

    def first_pair_coords(self, data):
        pair = find_pairs(data["grid"])[0]
        return pair["coordinates"]


# ===========================================================================
# 6. Winning, records, concede
# ===========================================================================
class FinishAndRecordsTests(LinkMatchCase):
    def test_greedy_solution_wins_the_game(self):
        data = self.fresh("classic", seed=50)
        turns = []
        guard = 0
        while data["status"] == "playing":
            guard += 1
            self.assertLess(guard, 200)
            pair = find_pairs(data["grid"])[0]
            final = self.play_pair(data, pair)[1]
            turns.append(data["last_event"].get("type"))
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["remaining"], 0)
        self.assertEqual(data["pairs_left"], 0)
        self.assertEqual(data["matched_pairs"], 32)
        self.assertEqual(data["moves"], 32)
        self.assertIsNone(data["selected"])
        self.assertIsNone(data["hint"])
        self.assertIsNotNone(data["ended_at"])
        self.assertEqual(data["outcome"] if "outcome" in data else "", "")
        self.assertEqual(data["last_event"]["type"], "win")
        self.assertIn("win", turns)
        self.assertTrue(final.finished)
        self.assertEqual(final.outcome, "puzzle_win")
        self.assertIn("全部 32 对", final.facts)
        view = self.game.public(data)
        self.assertEqual(view["status"], "won")
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertTrue(view["finished"])
        self.assertEqual(view["remaining"], 0)
        self.assertEqual(view["matched_pairs"], 32)
        self.assertEqual(view["pairs_left"], 0)
        self.assertEqual(view["new_best"], True)
        self.assertEqual(view["best_times"], {"easy": None, "classic": 1})
        self.assertEqual(view["best_time"], 1)
        self.assertEqual(view["last_event"]["type"], "win")

    def test_winning_easy_board_works_end_to_end(self):
        data = self.fresh("easy", seed=51)
        final = self.finish(data)
        self.assertTrue(final.finished)
        self.assertEqual(final.outcome, "puzzle_win")
        self.assertEqual(data["moves"], 18)
        view = self.game.public(data)
        self.assertEqual(view["status"], "won")
        self.assertEqual(view["best_times"], {"easy": 1, "classic": None})
        self.assertEqual(view["best_time"], 1)
        self.assertEqual(view["difficulty"], "easy")

    def test_multiple_seeds_are_solvable_for_both_difficulties(self):
        for difficulty in DIFFICULTY_ORDER:
            for seed in range(6):
                game = LinkMatchGame(clock=self.clock)
                rng = random.Random(seed)
                if difficulty == "classic":
                    data = game.start({}, rng)
                else:
                    data = game.restart({}, rng, {"difficulty": difficulty})
                guard = 0
                while data["status"] == "playing":
                    guard += 1
                    self.assertLess(guard, 200)
                    pairs = find_pairs(data["grid"])
                    self.assertTrue(pairs, (difficulty, seed))
                    pair = pairs[0]
                    (r1, c1), (r2, c2) = pair["coordinates"]
                    game.advance(data, {"action": "pick", "row": r1, "col": c1}, rng)
                    game.advance(data, {"action": "pick", "row": r2, "col": c2}, rng)
                self.assertEqual(data["status"], "won", (difficulty, seed))
                self.assertEqual(data["remaining"], 0)
                self.assertEqual(data["moves"], data["rows"] * data["cols"] // 2)
                self.assertEqual(data["matched_pairs"], data["rows"] * data["cols"] // 2)

    def test_best_time_is_recorded_per_difficulty(self):
        game = self.game
        clock = self.clock
        data = self.fresh("easy", seed=60)
        final = self.win_after(data, 12)
        self.assertTrue(final.finished)
        self.assertEqual(data["best_times"], {"easy": 12, "classic": None})
        self.assertTrue(data["new_best"])
        view = game.public(data)
        self.assertEqual(view["best_time"], 12)
        self.assertEqual(view["best_times"], {"easy": 12, "classic": None})
        self.assertTrue(view["new_best"])

        clock.now = 5000.0
        classic = game.restart({}, random.Random(61),
                               {"difficulty": "classic", "best_times": view["best_times"]})
        self.assertEqual(classic["best_times"], {"easy": 12, "classic": None})
        self.assertEqual(classic["difficulty"], "classic")
        final = self.win_after(classic, 30)
        self.assertTrue(final.finished)
        self.assertEqual(classic["best_times"], {"easy": 12, "classic": 30})
        self.assertEqual(game.public(classic)["best_time"], 30)

    def test_slower_win_keeps_old_best_and_marks_not_new_best(self):
        data = self.game.restart({}, random.Random(62),
                                 {"difficulty": "easy", "best_times": {"easy": 9, "classic": 40}})
        final = self.win_after(data, 15)
        self.assertTrue(final.finished)
        self.assertEqual(data["best_times"], {"easy": 9, "classic": 40})
        self.assertFalse(data["new_best"])
        view = self.game.public(data)
        self.assertEqual(view["best_time"], 9)
        self.assertFalse(view["new_best"])
        self.assertIn("没有刷新纪录", final.facts)

    def test_faster_win_updates_best_and_sets_new_best(self):
        data = self.game.restart({}, random.Random(63),
                                 {"difficulty": "easy", "best_times": {"easy": 9, "classic": 40}})
        final = self.win_after(data, 4)
        self.assertTrue(final.finished)
        self.assertEqual(data["best_times"], {"easy": 4, "classic": 40})
        self.assertTrue(data["new_best"])
        view = self.game.public(data)
        self.assertEqual(view["best_time"], 4)
        self.assertTrue(view["new_best"])
        self.assertEqual(view["last_event"].get("new_best"), True)
        self.assertIn("刷新", final.facts)

    def test_tied_best_is_not_an_improvement(self):
        data = self.game.restart({}, random.Random(64),
                                 {"difficulty": "easy", "best_times": {"easy": 9, "classic": None}})
        self.win_after(data, 9)
        self.assertEqual(data["best_times"]["easy"], 9)
        self.assertFalse(data["new_best"])

    def test_sub_second_win_records_the_one_second_minimum(self):
        data = self.fresh("easy", seed=65)
        self.clock.advance(0.4)
        final = self.win_after(data, 0.0)
        self.assertTrue(final.finished)
        self.assertEqual(self.game.public(data)["elapsed"], 0)
        self.assertEqual(data["best_times"]["easy"], MIN_BEST_TIME)

    def test_winning_elapsed_is_frozen(self):
        data = self.fresh("easy", seed=66)
        self.win_after(data, 7)
        ended = data["ended_at"]
        first_view = self.game.public(data)
        self.clock.advance(500)
        second_view = self.game.public(data)
        self.assertEqual(second_view["elapsed"], 7)
        self.assertEqual(first_view["elapsed"], 7)
        self.assertEqual(second_view["elapsed"], first_view["elapsed"])
        self.assertEqual(data["ended_at"], ended)

    def test_after_win_every_action_is_a_harmless_rejection(self):
        data = self.fresh("easy", seed=67)
        self.finish(data)
        snapshot = copy.deepcopy(data)
        for payload in ({"action": "pick", "row": 0, "col": 0}, {"row": 0, "col": 0},
                        {"action": "shuffle"}, {"action": "hint"},
                        {"action": "level", "value": "classic"}, '{"row":0,"col":0}'):
            turn = self.play(data, payload)
            self.assertFalse(turn.finished, repr(payload))
            self.assertTrue(turn.facts, repr(payload))
            self.assertEqual(data, snapshot, repr(payload))

    def test_concede_marks_stopped_and_freezes_state(self):
        data = self.fresh("classic", seed=68)
        self.pick(data, 0, 0)
        self.clock.advance(9)
        turn = self.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertIsNone(data["selected"])
        self.assertIsNotNone(data["ended_at"])
        self.assertEqual(data["last_event"]["type"], "stopped")
        self.assertEqual(data["best_times"], NO_RECORDS)
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertTrue(view["finished"])
        self.assertEqual(view["elapsed"], 9)
        self.assertIsNone(view["best_time"])
        self.clock.advance(100)
        self.assertEqual(self.game.public(data)["elapsed"], 9)
        self.assertIn("收在这里", turn.facts)

    def test_concede_before_start_does_not_start_the_clock(self):
        data = self.fresh("classic", seed=69)
        turn = self.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertIsNone(data["started_at"])
        self.assertIsNone(data["ended_at"])
        self.assertEqual(data["best_times"], NO_RECORDS)
        self.assertEqual(self.game.public(data)["elapsed"], 0)
        self.assertIn("还没有落子", turn.facts)

    def test_concede_is_idempotent(self):
        data = self.fresh("easy", seed=70)
        self.pick(data, 0, 0)
        first = self.concede(data)
        snapshot = copy.deepcopy(data)
        second = self.concede(data)
        self.assertEqual(data, snapshot)
        self.assertEqual(first.outcome, second.outcome)
        self.assertIn("收在这里", second.facts)
        third = self.play(data, {"action": "pick", "row": 0, "col": 1})
        self.assertEqual(data, snapshot)
        self.assertFalse(third.finished)
        self.assertIn("收起来", third.facts)

    def test_concede_after_win_does_not_rewrite_a_win(self):
        data = self.fresh("easy", seed=71)
        self.win_after(data, 6)
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertEqual(data, before)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["best_times"]["easy"], 6)

    def test_concede_on_non_dict_is_safe(self):
        for bad in (None, [], "x", 5):
            turn = self.game.concede(bad)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "stopped")


# ===========================================================================
# 7. Timer and pause hooks
# ===========================================================================
class TimerAndPauseTests(LinkMatchCase):
    def test_elapsed_is_zero_before_the_first_pick(self):
        data = self.fresh("classic", seed=80)
        self.clock.advance(50)
        self.assertEqual(self.game.public(data)["elapsed"], 0)
        self.assertIsNone(self.game.public(data)["started_at"])
        self.assertFalse(self.game.public(data)["started"])

    def test_elapsed_counts_from_the_first_pick(self):
        data = self.fresh("classic", seed=81)
        self.pick(data, 0, 0)
        self.assertEqual(data["started_at"], 1000.0)
        self.clock.advance(7.8)
        self.assertEqual(self.game.public(data)["elapsed"], 7)
        self.clock.advance(0.4)
        self.assertEqual(self.game.public(data)["elapsed"], 8)

    def test_hint_shuffle_and_level_do_not_start_the_clock(self):
        data = self.fresh("classic", seed=82)
        self.clock.advance(10)
        self.game.hint(data)
        self.clock.advance(10)
        self.play(data, {"action": "shuffle"}, rng=random.Random(1))
        self.clock.advance(10)
        self.play(data, {"action": "level", "value": "easy"}, rng=random.Random(2))
        self.clock.advance(10)
        self.assertIsNone(data["started_at"])
        self.assertEqual(self.game.public(data)["elapsed"], 0)

    def test_on_pause_freezes_elapsed_and_on_resume_shifts_start(self):
        data = self.fresh("classic", seed=83)
        self.pick(data, 0, 0)
        self.clock.advance(10)  # 1010: started_at=1000, elapsed would be 10
        self.game.on_pause(data, self.clock.now)
        self.assertEqual(data["paused_at"], 1010.0)
        self.clock.advance(50)
        view = self.game.public(data)
        self.assertEqual(view["elapsed"], 10)
        self.assertEqual(data["started_at"], 1000.0)
        self.game.on_resume(data, self.clock.now)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1050.0)
        self.clock.advance(5)
        self.assertEqual(self.game.public(data)["elapsed"], 15)

    def test_on_pause_without_started_round_is_a_noop(self):
        data = self.fresh("classic", seed=84)
        self.game.on_pause(data, 1000.0)
        self.assertIsNone(data["paused_at"])
        data["started_at"] = None
        self.game.on_pause(data, 1000.0)
        self.assertIsNone(data["paused_at"])

    def test_on_pause_is_idempotent_first_marker_wins(self):
        data = self.fresh("classic", seed=85)
        self.pick(data, 0, 0)
        self.game.on_pause(data, 1005.0)
        self.game.on_pause(data, 1020.0)
        self.assertEqual(data["paused_at"], 1005.0)

    def test_on_pause_rejects_invalid_or_early_timestamps(self):
        data = self.fresh("classic", seed=86)
        self.pick(data, 0, 0)
        for bad in (None, "x", float("nan"), float("inf"), True, 999.0, -5):
            self.game.on_pause(data, bad)
            self.assertIsNone(data["paused_at"], repr(bad))
        self.game.on_pause(data, 1000.5)
        self.assertEqual(data["paused_at"], 1000.5)

    def test_on_pause_ignores_terminal_rounds(self):
        won = self.fresh("easy", seed=87)
        self.finish(won)
        snapshot = copy.deepcopy(won)
        self.game.on_pause(won, self.clock.now + 100)
        self.assertEqual(won, snapshot)
        stopped = self.fresh("easy", seed=87)
        self.concede(stopped)
        snapshot = copy.deepcopy(stopped)
        self.game.on_pause(stopped, self.clock.now + 100)
        self.assertEqual(stopped, snapshot)

    def test_on_resume_without_marker_or_repeated_is_a_noop(self):
        data = self.fresh("classic", seed=88)
        self.pick(data, 0, 0)
        self.game.on_resume(data, 1500.0)
        self.assertEqual(data["started_at"], 1000.0)
        self.assertIsNone(data["paused_at"])
        self.game.on_pause(data, 1010.0)
        self.game.on_resume(data, 1050.0)
        self.assertEqual(data["started_at"], 1040.0)
        self.game.on_resume(data, 1090.0)
        self.assertEqual(data["started_at"], 1040.0)

    def test_on_resume_malformed_marker_or_invalid_now(self):
        data = self.fresh("classic", seed=89)
        self.pick(data, 0, 0)
        data["paused_at"] = "garbage"
        self.game.on_resume(data, 1200.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1000.0)
        data["paused_at"] = 1010.0
        self.game.on_resume(data, "later")
        self.assertEqual(data["paused_at"], 1010.0)  # kept until a usable time
        self.game.on_resume(data, 1050.0)
        self.assertEqual(data["paused_at"], None)
        self.assertEqual(data["started_at"], 1040.0)

    def test_stale_pause_marker_before_start_is_cleared(self):
        data = self.fresh("classic", seed=90)
        self.pick(data, 0, 0)
        data["paused_at"] = 900.0  # earlier than started_at
        self.game.on_resume(data, 1100.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1000.0)

    def test_resume_after_a_round_ended_while_paused_caps_at_end(self):
        data = self.fresh("classic", seed=91)
        self.pick(data, 0, 0)
        self.game.on_pause(data, 1010.0)
        data["ended_at"] = 1030.0
        data["status"] = "won"
        self.game.on_resume(data, 1200.0)
        self.assertEqual(data["started_at"], 1020.0)  # + (min(1200, 1030) - 1010)
        self.assertIsNone(data["paused_at"])

    def test_pause_span_is_excluded_from_the_recorded_best_time(self):
        data = self.fresh("easy", seed=92)
        self.pick(data, 0, 0)             # starts at 1000
        self.clock.advance(10)            # 1010
        self.game.on_pause(data, 1010.0)
        self.clock.advance(60)            # 1070 paused
        self.assertEqual(self.game.public(data)["elapsed"], 10)
        self.game.on_resume(data, 1070.0)  # started_at -> 1060
        self.clock.advance(15)            # 1085, elapsed should be 25
        self.assertEqual(self.game.public(data)["elapsed"], 25)
        # cancel the selection then finish without moving the clock further
        self.pick(data, 0, 0)
        guard = 0
        final = None
        while data["status"] == "playing":
            guard += 1
            self.assertLess(guard, 100)
            pair = find_pairs(data["grid"])[0]
            final = self.play_pair(data, pair)[1]
        self.assertEqual(self.game.public(data)["elapsed"], 25)
        self.assertEqual(data["best_times"]["easy"], 25)
        self.assertTrue(final.finished)
        self.assertEqual(final.outcome, "puzzle_win")
        self.assertIn("用时 25 秒", final.facts)

    def test_malformed_timer_fields_are_tolerated(self):
        for bad in (None, [], "data", 7):
            self.assertEqual(self.game._elapsed(bad), 0)
        data = self.fresh("classic", seed=93)
        data["started_at"] = "soon"
        self.assertEqual(self.game.public(data)["elapsed"], 0)
        self.assertIsNone(self.game.public(data)["started_at"])
        data["started_at"] = 1000.0
        data["paused_at"] = float("nan")
        data["ended_at"] = None
        self.assertEqual(self.game.public(data)["elapsed"], 0)
        self.game.on_resume(data, 1100.0)
        self.assertIsNone(data["paused_at"])
        self.clock.now = 1100.0
        self.assertEqual(self.game.public(data)["elapsed"], 100)


# ===========================================================================
# 8. Restart / previous-view whitelist
# ===========================================================================
class RestartTests(LinkMatchCase):
    def test_restart_reads_only_safe_fields_and_ignores_forged_state(self):
        view = self.fresh("easy", seed=100)
        view = self.game.public(view)
        forged = copy.deepcopy(view)
        forged.update({
            "difficulty": "easy",
            "best_times": {"easy": 12, "classic": 30},
            "best_time": 1,
            "moves": 9999,
            "remaining": 2,
            "pairs_left": 1,
            "matched_pairs": 31,
            "elapsed": 9999,
            "started_at": 1.0,
            "status": "won",
            "outcome": "puzzle_win",
            "finished": True,
            "new_best": True,
            "selected": {"row": 0, "col": 0},
            "hint": {"coordinates": [[0, 0], [0, 1]], "symbol": "春", "text": "伪造"},
            "shuffle_count": 42,
            "auto_shuffle_count": 17,
            "last_event": {"seq": 999, "type": "win", "new_best": True},
            "event_seq": 123,
            "hint_count": 9,
            "paused_at": 1.0,
            "ended_at": 2.0,
            "unknown_field": "ignored",
        })
        fresh = self.game.restart({}, random.Random(101), forged)
        self.assertEqual(fresh["difficulty"], "easy")
        self.assertEqual(fresh["best_times"], {"easy": 12, "classic": 30})
        self.assertEqual((fresh["rows"], fresh["cols"]), (6, 6))
        self.assertEqual(fresh["remaining"], 36)
        self.assertEqual(fresh["pairs_left"], 18)
        self.assertEqual(fresh["matched_pairs"], 0)
        self.assertEqual(fresh["moves"], 0)
        self.assertEqual(fresh["status"], "playing")
        self.assertIsNone(fresh["started_at"])
        self.assertIsNone(fresh["ended_at"])
        self.assertIsNone(fresh["paused_at"])
        self.assertIsNone(fresh["selected"])
        self.assertIsNone(fresh["hint"])
        self.assertEqual(fresh["shuffle_count"], 0)
        self.assertEqual(fresh["auto_shuffle_count"], 0)
        self.assertEqual(fresh["event_seq"], 0)
        self.assertEqual(fresh["last_event"], {"seq": 0, "type": "start"})
        self.assertFalse(fresh["new_best"])
        self.assertTrue(self.game._data_ok(fresh))
        self.assertTrue(has_connectable_pair(fresh["grid"]))
        self.assertNotIn("unknown_field", fresh)

    def test_restart_defaults_without_previous_view(self):
        for previous in (None, {}, [], "nope", 3, True):
            data = self.game.restart({}, random.Random(110), previous)
            self.assertEqual(data["difficulty"], "classic")
            self.assertEqual(data["best_times"], NO_RECORDS)
            self.assertEqual(data["rows"], 8)
            self.assertEqual(data["remaining"], 64)

    def test_restart_keeps_only_known_difficulty_and_falls_back(self):
        for forged, expected in (("easy", "easy"), ("classic", "classic"),
                                 ("expert", "classic"), ("EASY", "classic"),
                                 (True, "classic"), (["easy"], "classic"),
                                 ({"value": "easy"}, "classic"), (None, "classic")):
            data = self.game.restart({}, random.Random(111), {"difficulty": forged})
            self.assertEqual(data["difficulty"], expected, repr(forged))

    def test_restart_filters_invalid_best_times(self):
        bad_values = [0, -1, True, False, 1.5, 1.0, "12", None, [], {}, 10 ** 9,
                      MAX_BEST_TIME + 1, -MAX_BEST_TIME, float("nan"), float("inf")]
        for bad in bad_values:
            fresh = self.game.restart({}, random.Random(112),
                                      {"best_times": {"easy": bad, "classic": 7}})
            self.assertEqual(fresh["best_times"], {"easy": None, "classic": 7}, repr(bad))
        valid = self.game.restart({}, random.Random(112),
                                  {"best_times": {"easy": MIN_BEST_TIME, "classic": MAX_BEST_TIME}})
        self.assertEqual(valid["best_times"],
                         {"easy": MIN_BEST_TIME, "classic": MAX_BEST_TIME})

    def test_restart_ignores_non_mapping_best_times(self):
        for bad in (None, 12, "12", [1, 2], True, {"other": 3}):
            fresh = self.game.restart({}, random.Random(113), {"best_times": bad})
            self.assertEqual(fresh["best_times"], NO_RECORDS, repr(bad))
        no_unknown = self.game.restart({}, random.Random(113),
                                       {"best_times": {"easy": 3, "classic": None, "expert": 9}})
        self.assertEqual(no_unknown["best_times"], {"easy": 3, "classic": None})
        partial = self.game.restart({}, random.Random(113),
                                    {"best_times": {"easy": 2, "unknown": 4}})
        self.assertEqual(partial["best_times"], {"easy": 2, "classic": None})

    def test_restart_does_not_repeat_the_same_initial_board(self):
        first = self.game.start({}, random.Random(114))
        previous_view = self.game.public(first)
        second = self.game.restart({}, random.Random(115), previous_view)
        self.assertNotEqual(second["grid"], previous_view["grid"])
        self.assertEqual(Counter(c for row in second["grid"] for c in row if c),
                         Counter(c for row in first["grid"] for c in row if c))
        self.assertTrue(has_connectable_pair(second["grid"]))

    def test_restart_avoids_the_same_board_even_with_a_noop_rng(self):
        first = self.game.start({}, NoopRng())
        previous_view = self.game.public(first)
        second = self.game.restart({}, NoopRng(), previous_view)
        self.assertNotEqual(second["grid"], previous_view["grid"])
        self.assertEqual(second["remaining"], 64)
        self.assertTrue(has_connectable_pair(second["grid"]))
        self.assertTrue(self.game._data_ok(second))
        self.assertEqual(Counter(c for row in second["grid"] for c in row if c),
                         Counter(c for row in first["grid"] for c in row if c))

    def test_restart_never_carries_the_previous_grid_into_state(self):
        forged = {
            "difficulty": "classic",
            "grid": [[0] * 8 for _ in range(8)],
            "best_times": {"easy": 5, "classic": 11},
            "status": "won",
        }
        data = self.game.restart({}, random.Random(116), forged)
        self.assertEqual(data["remaining"], 64)
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["status"], "playing")
        self.assertTrue(all(data["grid"][r][c] not in (0, None) for r in range(8) for c in range(8)))
        self.assertTrue(all(cell in SYMBOL_SET for row in data["grid"] for cell in row))
        self.assertTrue(has_connectable_pair(data["grid"]))
        self.assertEqual(data["best_times"], {"easy": 5, "classic": 11})

    def test_restart_ignores_malformed_previous_grid_for_comparison(self):
        for grid in ("bad", [1, 2, 3], [["x"] * 8] * 8, [[True] * 8 for _ in range(8)], None):
            data = self.game.restart({}, random.Random(117),
                                     {"difficulty": "easy", "grid": grid})
            self.assertEqual(data["difficulty"], "easy")
            self.assertTrue(self.game._data_ok(data))
            self.assertEqual(data["remaining"], 36)

    def test_restart_after_a_real_win_carries_difficulty_and_record(self):
        first = self.fresh("easy", seed=118)
        self.win_after(first, 18)
        view = self.game.public(first)
        self.assertEqual(view["best_time"], 18)
        self.clock.now = 5000.0
        second = self.game.restart({}, random.Random(119), view)
        self.assertEqual(second["difficulty"], "easy")
        self.assertEqual(second["best_times"], {"easy": 18, "classic": None})
        self.assertEqual(second["status"], "playing")
        self.assertIsNone(second["started_at"])
        self.assertIsNone(second["selected"])
        self.assertEqual(second["remaining"], 36)
        # the fresh deal is not the finished (mostly empty) board
        self.assertNotEqual(second["grid"], view["grid"])
        public = self.game.public(second)
        self.assertEqual(public["best_time"], 18)
        self.assertFalse(public["new_best"])
        self.assertEqual(public["elapsed"], 0)

    def test_restart_with_forged_extra_best_time_fields_does_not_leak(self):
        forged = {
            "difficulty": "classic",
            "best_time": 1,
            "best_times": {"classic": 25},
            "best_times_by_difficulty": {"classic": 1},
        }
        data = self.game.restart({}, random.Random(120), forged)
        self.assertNotIn("best_times_by_difficulty", data)
        self.assertEqual(data["best_times"], {"easy": None, "classic": 25})
        self.assertNotIn("best_time", data)


# ===========================================================================
# 9. Public view allowlist, copy isolation and malformed data tolerance
# ===========================================================================
class PublicViewTests(LinkMatchCase):
    def test_public_key_allowlist_is_exact(self):
        data = self.fresh("classic", seed=130)
        view = self.game.public(data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertEqual(view["rows"], 8)
        self.assertEqual(view["cols"], 8)
        self.assertEqual(view["difficulty"], "classic")
        self.assertEqual(view["difficulty_name"], "经典")
        self.assertEqual(len(view["difficulties"]), 2)
        for entry in view["difficulties"]:
            self.assertEqual(set(entry), DIFFICULTY_KEYS)
        self.assertEqual([entry["id"] for entry in view["difficulties"]], list(DIFFICULTY_ORDER))
        self.assertEqual(view["best_times"], NO_RECORDS)
        self.assertIsNone(view["best_time"])
        self.assertIsNone(view["selected"])
        self.assertIsNone(view["hint"])
        self.assertEqual(view["remaining"], 64)
        self.assertEqual(view["total_pairs"], 32)
        self.assertEqual(view["pairs_left"], 32)
        self.assertEqual(view["matched_pairs"], 0)
        self.assertEqual(view["moves"], 0)
        self.assertEqual(view["elapsed"], 0)
        self.assertIsNone(view["started_at"])
        self.assertFalse(view["started"])
        self.assertEqual(view["status"], "playing")
        self.assertFalse(view["finished"])
        self.assertEqual(view["outcome"], "")
        self.assertFalse(view["new_best"])
        self.assertEqual(view["shuffle_count"], 0)
        self.assertEqual(view["auto_shuffle_count"], 0)
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})

    def test_public_grid_is_a_clean_two_dimensional_allowlist(self):
        data = self.fresh("easy", seed=131)
        view = self.game.public(data)
        self.assertEqual(len(view["grid"]), 6)
        self.assertTrue(all(len(row) == 6 for row in view["grid"]))
        for row in view["grid"]:
            for cell in row:
                self.assertTrue(cell == 0 or (isinstance(cell, str) and cell in SYMBOL_SET))
        self.assertEqual(view["grid"], data["grid"])

    def test_public_does_not_leak_private_fields(self):
        data = self.fresh("classic", seed=132)
        self.pick(data, 0, 0)
        self.game.hint(data)
        view = self.game.public(data)
        self.assertFalse(PRIVATE_KEYS & set(view))
        dumped = json.dumps(view, ensure_ascii=False)
        for private in ("event_seq", "hint_count", "paused_at", "ended_at", "rng",
                        "shuffle_log", "solutions", "initial_grid"):
            self.assertNotIn(f'"{private}"', dumped)

    def test_public_is_a_deep_copy_and_isolated_from_mutation(self):
        data = self.fresh("easy", seed=133)
        self.pick(data, 0, 0)
        self.game.hint(data)
        original = copy.deepcopy(data)
        view = self.game.public(data)
        view["grid"][0][0] = "改"
        view["grid"][0].append("改")
        view["best_times"]["easy"] = 999
        view["difficulties"][0]["name"] = "改"
        view["selected"]["row"] = 99
        view["hint"]["coordinates"][0][0] = 99
        view["last_event"]["type"] = "evil"
        view["last_event"]["coordinates"][0].append(99)
        fresh = self.game.public(data)
        self.assertEqual(data, original)
        self.assertEqual(fresh["grid"], original["grid"])
        self.assertNotIn("改", json.dumps(fresh, ensure_ascii=False))
        self.assertEqual(fresh["best_times"], original["best_times"])
        self.assertEqual(fresh["difficulties"][0]["name"], "轻松")
        self.assertEqual(fresh["selected"], original["selected"])
        self.assertEqual(fresh["hint"], original["hint"])
        self.assertEqual(fresh["last_event"], original["last_event"])
        # structural copies, not shared references
        self.assertIsNot(view["grid"], data["grid"])
        self.assertIsNot(view["grid"][0], data["grid"][0])
        self.assertIsNot(view["best_times"], data["best_times"])
        self.assertIsNot(view["last_event"], data["last_event"])
        self.assertIsNot(view["hint"], data["hint"])
        self.assertIsNot(view["selected"], data["selected"])

    def test_public_last_event_is_sanitized(self):
        data = self.fresh("classic", seed=134)
        data["last_event"] = {
            "seq": 7, "type": "remove", "coordinates": [[0, 0], [0, 1]],
            "path": [[0, 0], [-1, 0], [-1, 3], [0, 3]], "turns": 2,
            "symbol": "春", "symbols": ["春", "春"], "reason": "blocked",
            "new_best": True, "shuffle_count": 2, "auto_shuffle_count": 1,
            "moved": 3, "difficulty": "easy", "hidden": "leak", "moves": 999,
        }
        view = self.game.public(data)
        event = view["last_event"]
        self.assertTrue(set(event).issubset(EVENT_KEYS))
        self.assertNotIn("hidden", event)
        self.assertNotIn("moves", event)
        self.assertEqual(event["seq"], 7)
        self.assertEqual(event["type"], "remove")
        self.assertEqual(event["path"], [[0, 0], [-1, 0], [-1, 3], [0, 3]])
        self.assertEqual(event["coordinates"], [[0, 0], [0, 1]])
        self.assertEqual(event["turns"], 2)

        data["last_event"] = {
            "seq": "x", "type": "evil", "coordinates": [[99, 99], [0, 0]],
            "path": [[0, 0], [99, 0], [0, 3]], "turns": 9, "symbol": "<script>",
            "reason": "whatever", "auto_shuffle_count": -4, "moved": True,
            "difficulty": "nightmare", "new_best": "yes",
        }
        event = self.game.public(data)["last_event"]
        self.assertEqual(set(event).issubset(EVENT_KEYS), True)
        self.assertEqual(event["seq"], 0)
        self.assertEqual(event["type"], "start")
        for key in ("coordinates", "path", "turns", "symbol", "reason",
                    "auto_shuffle_count", "moved", "difficulty"):
            self.assertNotIn(key, event)
        self.assertFalse(event.get("new_best", False))

    def test_public_sanitizes_selected_hint_and_unknown_symbols(self):
        data = self.fresh("easy", seed=135)
        data["selected"] = {"row": 99, "col": 0}
        self.assertIsNone(self.game.public(data)["selected"])
        data["selected"] = {"row": 0, "col": 0, "extra": 1}
        self.assertIsNone(self.game.public(data)["selected"])
        data["selected"] = {"row": True, "col": 0}
        self.assertIsNone(self.game.public(data)["selected"])
        data["selected"] = None
        data["hint"] = {"coordinates": [[0, 0], [0, 0]], "symbol": "春", "text": "x"}
        self.assertIsNone(self.game.public(data)["hint"])
        data["hint"] = {"coordinates": [[0, 0], [99, 0]], "symbol": "春", "text": "x"}
        self.assertIsNone(self.game.public(data)["hint"])
        data["hint"] = {"coordinates": [[0, 0], [0, 1]], "symbol": "★", "text": "x"}
        self.assertIsNone(self.game.public(data)["hint"])
        data["hint"] = None
        data["grid"][0][0] = "★"
        view = self.game.public(data)
        self.assertEqual(view["grid"][0][0], 0)
        for row in view["grid"]:
            for cell in row:
                self.assertTrue(cell == 0 or cell in SYMBOL_SET)

    def test_public_status_and_outcome_mapping(self):
        playing = self.fresh("easy", seed=136)
        view = self.game.public(playing)
        self.assertEqual((view["status"], view["outcome"], view["finished"]), ("playing", "", False))
        stopped = self.fresh("easy", seed=136)
        self.concede(stopped)
        view = self.game.public(stopped)
        self.assertEqual((view["status"], view["outcome"], view["finished"]), ("stopped", "stopped", True))
        won = self.fresh("easy", seed=136)
        self.finish(won)
        view = self.game.public(won)
        self.assertEqual((view["status"], view["outcome"], view["finished"]), ("won", "puzzle_win", True))
        self.assertEqual(view["new_best"], True)

    def test_public_tolerates_none_and_garbage_data(self):
        for bad in (None, [], "x", 3, True, {}, {"grid": "bad"}, {"difficulty": "nightmare"},
                    {"difficulty": "easy", "grid": [["春"]], "status": "weird"},
                    {"rows": 3, "cols": 3, "grid": [[0] * 8] * 8}):
            view = self.game.public(bad)
            self.assertEqual(set(view), PUBLIC_KEYS, repr(bad))
            self.assertIn(view["difficulty"], DIFFICULTIES)
            self.assertEqual(len(view["grid"]), view["rows"])
            self.assertTrue(all(len(row) == view["cols"] for row in view["grid"]))
            self.assertIn(view["status"], STATUSES)
            self.assertIsInstance(view["last_event"], dict)
            self.assertIsInstance(view["difficulties"], list)
            json.dumps(view, ensure_ascii=False)

    def test_public_view_is_json_serializable_in_every_phase(self):
        data = self.fresh("classic", seed=137)
        json.dumps(self.game.public(data), ensure_ascii=False)
        pair = find_pairs(data["grid"])[0]
        self.play_pair(data, pair)
        json.dumps(self.game.public(data), ensure_ascii=False)
        self.game.hint(data)
        json.dumps(self.game.public(data), ensure_ascii=False)
        self.finish(data)
        json.dumps(self.game.public(data), ensure_ascii=False)
        self.assertEqual(json.loads(json.dumps(self.game.public(data), ensure_ascii=False)),
                         self.game.public(data))

    def test_public_view_reflects_shuffle_counters(self):
        data = self.tiles(DEADLOCK_TILES)
        self.pick(data, 0, 0, rng=random.Random(1))
        self.pick(data, 0, 1, rng=random.Random(2))
        self.play(data, {"action": "shuffle"}, rng=random.Random(3))
        view = self.game.public(data)
        self.assertEqual(view["auto_shuffle_count"], 1)
        self.assertEqual(view["shuffle_count"], 1)
        self.assertEqual(view["last_event"]["type"], "shuffle")


# ===========================================================================
# 10. Protocol parsing, level switching and malformed state
# ===========================================================================
class ProtocolTests(LinkMatchCase):
    def test_parse_move_accepts_the_documented_shapes(self):
        self.assertEqual(parse_move('{"action":"pick","row":2,"col":3}'),
                         {"action": "pick", "row": 2, "col": 3})
        self.assertEqual(parse_move('{"row":2,"col":3}'),
                         {"action": "pick", "row": 2, "col": 3})
        self.assertEqual(parse_move({"action": "pick", "row": 2, "col": 3}),
                         {"action": "pick", "row": 2, "col": 3})
        self.assertEqual(parse_move({"row": 0, "col": 7}),
                         {"action": "pick", "row": 0, "col": 7})
        self.assertEqual(parse_move('  {"action": "pick", "row": 0, "col": 0}  '),
                         {"action": "pick", "row": 0, "col": 0})
        self.assertEqual(parse_move('{"action":"shuffle"}'), {"action": "shuffle"})
        self.assertEqual(parse_move('{"action": "hint"}'), {"action": "hint"})
        self.assertEqual(parse_move('{"action":"pick","row":5,"col":5}', 6, 6),
                         {"action": "pick", "row": 5, "col": 5})
        # the custom board size is enforced
        self.assertIsNone(parse_move('{"row":6,"col":0}', 6, 6))

    def test_parse_move_rejects_non_pick_actions_and_malformed_json(self):
        for bad in ('{"action":"jump","row":0,"col":0}', '{"action":"level","value":"easy"}',
                    '{"row":0}', '{"col":0}', "[]", "null", "3", '"x"', "{"):
            self.assertIsNone(parse_move(bad), bad)

    def test_parse_level_accepts_only_known_levels(self):
        self.assertEqual(parse_level('{"action":"level","value":"easy"}'), "easy")
        self.assertEqual(parse_level('{"action":"level","value":"classic"}'), "classic")
        self.assertEqual(parse_level({"action": "level", "value": "easy"}), "easy")
        for bad in ('{"action":"level","value":"normal"}', '{"action":"level"}',
                    '{"action":"level","value":"EASY"}', '{"action":"level","value":true}',
                    '{"action":"level","value":1}', '{"action":"level","value":["easy"]}',
                    '{"action":"level","value":"easy","row":0}', '{"value":"easy"}',
                    '{"action":"pick","value":"easy"}', "[]", None, 3,
                    {"action": "level", "value": "easy", "extra": 1},
                    {"action": "level", "value": None}):
            self.assertIsNone(parse_level(bad), repr(bad))

    def test_parse_move_does_not_accept_booleans_floats_or_string_numbers(self):
        for bad in ({"action": "pick", "row": True, "col": 0},
                    {"action": "pick", "row": 0, "col": False},
                    {"action": "pick", "row": 1.0, "col": 0},
                    {"action": "pick", "row": 0, "col": 1.0},
                    {"action": "pick", "row": "1", "col": 0},
                    {"action": "pick", "row": 0, "col": "0"},
                    {"action": "pick", "row": 0, "col": 0, "x": 0},
                    {"row": 0, "col": 0, "x": 0}):
            self.assertIsNone(parse_move(bad), repr(bad))

    def test_class_contract(self):
        game = LinkMatchGame()
        self.assertIsInstance(game, Game)
        self.assertEqual(type(game).__name__, "LinkMatchGame")
        self.assertEqual(LinkMatchGame.name, "连连看")
        self.assertTrue(REQUIRED_ALIASES.issubset(set(LinkMatchGame.aliases)))
        self.assertIs(LinkMatchGame.category, PUZZLE_GAMES)
        self.assertEqual(LinkMatchGame.web_script, "games/link-match.js")
        self.assertEqual(len(LinkMatchGame.icon), 1)
        self.assertTrue(LinkMatchGame.icon.strip())
        self.assertEqual(LinkMatchGame.duration, "2–8 分钟")
        numbers = [int(value) for value in re.findall(r"\d+", LinkMatchGame.duration)]
        self.assertEqual((numbers[0], numbers[1]), (2, 8))
        self.assertIsInstance(LinkMatchGame.description, str)
        self.assertTrue(LinkMatchGame.description)
        self.assertIsInstance(LinkMatchGame.quick_messages, tuple)
        for item in LinkMatchGame.quick_messages:
            self.assertEqual(len(item), 2)
            self.assertTrue(all(isinstance(part, str) and part for part in item))

    def test_controls_are_custom_buttons(self):
        controls = self.game.controls(self.fresh("easy", seed=140))
        self.assertEqual(controls["type"], "custom")
        self.assertTrue(controls["again_label"])
        self.assertTrue(controls["concede_label"])

    def test_level_switch_before_start_redeals(self):
        data = self.fresh("classic", seed=141)
        old_board = copy.deepcopy(data["grid"])
        probe = ShuffleProbe(seed=9)
        turn = self.play(data, {"action": "level", "value": "easy"}, rng=probe)
        self.assertFalse(turn.finished)
        self.assertGreaterEqual(probe.calls, 1)
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual((data["rows"], data["cols"]), (6, 6))
        self.assertEqual(data["remaining"], 36)
        self.assertEqual(data["pairs_left"], 18)
        self.assertEqual(data["matched_pairs"], 0)
        self.assertEqual(data["moves"], 0)
        self.assertIsNone(data["started_at"])
        self.assertIsNone(data["selected"])
        self.assertIsNone(data["hint"])
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["last_event"]["type"], "level")
        self.assertNotEqual(data["grid"], old_board)
        self.assertTrue(has_connectable_pair(data["grid"]))
        self.assertTrue(self.game._data_ok(data))
        view = self.game.public(data)
        self.assertEqual(view["difficulty"], "easy")
        self.assertEqual(view["difficulty_name"], "轻松")
        self.assertEqual(len(view["grid"]), 6)
        self.assertEqual(view["remaining"], 36)
        self.assertEqual(view["elapsed"], 0)
        self.assertIn("轻松", turn.facts)

    def test_level_switch_keeps_best_times_for_both_difficulties(self):
        data = self.game.restart({}, random.Random(142),
                                 {"difficulty": "classic",
                                  "best_times": {"easy": 6, "classic": 11}})
        self.play(data, {"action": "level", "value": "easy"}, rng=random.Random(1))
        self.assertEqual(data["best_times"], {"easy": 6, "classic": 11})
        view = self.game.public(data)
        self.assertEqual(view["best_time"], 6)
        self.assertEqual(view["best_times"], {"easy": 6, "classic": 11})
        self.play(data, {"action": "level", "value": "classic"}, rng=random.Random(2))
        self.assertEqual(data["best_times"], {"easy": 6, "classic": 11})
        self.assertEqual(self.game.public(data)["best_time"], 11)

    def test_level_switch_to_same_level_is_a_noop(self):
        data = self.fresh("easy", seed=143)
        before = copy.deepcopy(data)
        turn = self.play(data, {"action": "level", "value": "easy"})
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("已经是", turn.facts)

    def test_level_switch_is_locked_after_first_pick(self):
        data = self.fresh("classic", seed=144)
        self.pick(data, 0, 0)
        before = copy.deepcopy(data)
        turn = self.play(data, {"action": "level", "value": "easy"}, rng=random.Random(1))
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("锁定", turn.facts)
        self.assertEqual(data["difficulty"], "classic")

    def test_level_switch_is_locked_after_a_move(self):
        data = self.fresh("classic", seed=145)
        pair = find_pairs(data["grid"])[0]
        self.play_pair(data, pair)
        before = copy.deepcopy(data)
        self.play(data, {"action": "level", "value": "easy"}, rng=random.Random(1))
        self.assertEqual(data, before)
        self.assertEqual(data["difficulty"], "classic")

    def test_level_switch_after_shuffle_before_start_is_allowed(self):
        data = self.fresh("classic", seed=146)
        self.play(data, {"action": "shuffle"}, rng=random.Random(1))
        self.assertEqual(data["shuffle_count"], 1)
        self.assertIsNone(data["started_at"])
        self.play(data, {"action": "level", "value": "easy"}, rng=random.Random(2))
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(data["shuffle_count"], 0)
        self.assertIsNone(data["started_at"])

    def test_level_switch_is_locked_after_win_or_stop(self):
        won = self.fresh("easy", seed=147)
        self.finish(won)
        snapshot = copy.deepcopy(won)
        turn = self.play(won, {"action": "level", "value": "classic"}, rng=random.Random(1))
        self.assertEqual(won, snapshot)
        self.assertIn("锁定", turn.facts)
        stopped = self.fresh("easy", seed=147)
        self.concede(stopped)
        snapshot = copy.deepcopy(stopped)
        turn = self.play(stopped, {"action": "level", "value": "classic"}, rng=random.Random(1))
        self.assertEqual(stopped, snapshot)
        self.assertIn("锁定", turn.facts)

    def test_level_switch_rejects_invalid_values_without_touching_state(self):
        data = self.fresh("classic", seed=148)
        snapshot = copy.deepcopy(data)
        probe = ShuffleProbe(seed=2)
        for payload in ({"action": "level", "value": "normal"},
                        {"action": "level", "value": "EASY"},
                        {"action": "level", "value": True},
                        {"action": "level", "value": 1},
                        {"action": "level"},
                        {"action": "level", "value": "easy", "row": 0}):
            turn = self.play(data, payload, rng=probe)
            self.assertFalse(turn.finished)
            self.assertEqual(data, snapshot, repr(payload))
        self.assertEqual(probe.calls, 0)

    def test_level_switch_resets_counters_but_not_records(self):
        data = self.game.restart({}, random.Random(149),
                                 {"difficulty": "classic",
                                  "best_times": {"easy": 4, "classic": 12}})
        data["shuffle_count"] = 3
        data["auto_shuffle_count"] = 2
        data["hint_count"] = 5
        self.play(data, {"action": "level", "value": "easy"}, rng=random.Random(1))
        self.assertEqual(data["shuffle_count"], 0)
        self.assertEqual(data["auto_shuffle_count"], 0)
        self.assertEqual(data["hint_count"], 0)
        self.assertEqual(data["best_times"], {"easy": 4, "classic": 12})


class MalformedStateTests(LinkMatchCase):
    def _valid(self):
        data = self.fresh("easy", seed=150)
        return data

    def test_advance_rejects_non_dict_state(self):
        for bad in (None, [], "x", 5, True):
            turn = self.game.advance(bad, '{"row":0,"col":0}', self.rng)
            self.assertFalse(turn.finished)
            self.assertIn("状态", turn.facts)

    def test_advance_rejects_broken_structures_without_mutation(self):
        broken = [
            lambda d: d.pop("grid"),
            lambda d: d.__setitem__("grid", "bad"),
            lambda d: d["grid"].pop(),
            lambda d: d["grid"][0].pop(),
            lambda d: d["grid"][0].__setitem__(0, "★"),
            lambda d: d["grid"][0].__setitem__(0, 1),
            lambda d: d["grid"][0].__setitem__(0, True),
            lambda d: d.__setitem__("difficulty", "expert"),
            lambda d: d.__setitem__("rows", 8),
            lambda d: d.__setitem__("cols", 8),
            lambda d: d.__setitem__("status", "paused"),
            lambda d: d.__setitem__("status", None),
            lambda d: d.__setitem__("remaining", True),
            lambda d: d.__setitem__("remaining", 34),
            lambda d: d.__setitem__("remaining", 30),
            lambda d: d.__setitem__("pairs_left", 17),
            lambda d: d.__setitem__("pairs_left", 16),
            lambda d: d.__setitem__("matched_pairs", -1),
            lambda d: d.__setitem__("matched_pairs", True),
            lambda d: d.__setitem__("moves", -1),
            lambda d: d.__setitem__("moves", 1.0),
            lambda d: d.__setitem__("moves", True),
            lambda d: d.__setitem__("event_seq", -1),
            lambda d: d.__setitem__("shuffle_count", 1.0),
            lambda d: d.__setitem__("auto_shuffle_count", -1),
            lambda d: d.__setitem__("selected", {"row": 99, "col": 0}),
            lambda d: d.__setitem__("selected", {"row": 0, "col": 0}),
            lambda d: d.__setitem__("selected", {"row": True, "col": 0}),
            lambda d: d.__setitem__("selected", {"row": 0, "col": 0, "x": 1}),
            lambda d: d.__setitem__("selected", [0, 0]),
            lambda d: d.__setitem__("best_times", {"easy": 3}),
            lambda d: d.__setitem__("best_times", {"easy": True, "classic": None}),
            lambda d: d.__setitem__("best_times", {"easy": 0, "classic": None}),
            lambda d: d.__setitem__("best_times", "bad"),
            lambda d: d.__setitem__("best_times", None),
            lambda d: d["grid"].__setitem__(0, [d["grid"][0][0]] * 5 + [d["grid"][0][1]]),
        ]
        for mutate in broken:
            data = self._valid()
            mutate(data)
            before = copy.deepcopy(data)
            probe = ShuffleProbe(seed=1)
            try:
                turn = self.game.advance(data, '{"row":0,"col":0}', probe)
            except Exception as error:  # noqa: BLE001 - test should fail with context
                self.fail(f"advance raised {type(error).__name__}: {error}")
            self.assertFalse(turn.finished)
            self.assertEqual(data, before)
            self.assertEqual(probe.calls, 0)

    def test_hint_and_concede_tolerate_broken_states(self):
        data = self._valid()
        data["grid"] = "bad"
        data["best_times"] = "bad"
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")

    def test_on_pause_and_on_resume_tolerate_broken_inputs(self):
        for bad in (None, [], "x", 5, {}, {"started_at": "soon"}, {"started_at": 10.0}):
            self.game.on_pause(bad, 20.0)
            self.game.on_resume(bad, 20.0)
        data = self._valid()
        data["started_at"] = 100.0
        data["paused_at"] = 50.0
        self.game.on_resume(data, 200.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 100.0)

    def test_data_with_odd_symbol_counts_is_rejected(self):
        data = self.fresh("easy", seed=151)
        data["grid"][0][0] = "春" if data["grid"][0][0] != "春" else "夏"
        if Counter(c for row in data["grid"] for c in row if c).get("秋", 0) % 2 == 0:
            pass
        # force an odd count for one symbol without changing totals
        flat = [(r, c) for r in range(6) for c in range(6)]
        r1, c1 = flat[0]
        r2, c2 = flat[1]
        data["grid"][r1][c1], data["grid"][r2][c2] = data["grid"][r2][c2], data["grid"][r1][c1]
        counts = Counter(c for row in data["grid"] for c in row if c)
        # a swap preserves counts; explicitly corrupt one cell to a different symbol
        data["grid"][r1][c1] = next(s for s in SYMBOLS[:9] if s != data["grid"][r1][c1])
        counts = Counter(c for row in data["grid"] for c in row if c)
        self.assertTrue(any(count % 2 for count in counts.values()))
        before = copy.deepcopy(data)
        turn = self.game.advance(data, '{"row":0,"col":0}', self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)

    def test_state_with_won_status_but_tiles_left_is_rejected(self):
        # Valid 2-tile fixture, then corrupt the terminal status.
        data = self.tiles([(0, 0, "春"), (0, 1, "春")])
        data["status"] = "won"
        before = copy.deepcopy(data)
        turn = self.game.advance(data, '{"row":0,"col":0}', self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertFalse(self.game._data_ok(data))


# ===========================================================================
# 11. Copy: opening, instructions, describe_action, scene_details
# ===========================================================================
class CopyTests(LinkMatchCase):
    def test_opening_explains_rules_and_current_difficulty(self):
        data = self.fresh("classic", seed=160)
        turn = self.game.opening(data)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        for needle in ("8×8", "经典", "32 对", "不超过两个转角", "外圈", "自动重排",
                       "重排", "提示", "计时", "最佳用时", "先点一张牌"):
            self.assertIn(needle, turn.facts, needle)

    def test_opening_for_easy_mentions_the_6x6_board_and_record(self):
        data = self.game.restart({}, random.Random(161),
                                 {"difficulty": "easy", "best_times": {"easy": 14, "classic": None}})
        facts = self.game.opening(data).facts
        for needle in ("6×6", "轻松", "18 对", "14 秒", "切换"):
            self.assertIn(needle, facts, needle)

    def test_instructions_cover_the_full_protocol(self):
        data = self.fresh("easy", seed=162)
        text = self.game.instructions(data)
        for needle in ("6×6", "18 对", "经典", "8×8", "32 对", "不超过两个转角",
                       "绕出棋盘边界", "-1", "rows", "0-based", "turns", "matched_pairs",
                       "pairs_left", "remaining", "auto_shuffle", "auto_shuffle_count",
                       "last_event", "path", "shuffle_count", "shuffle", "hint",
                       "puzzle_win", "stopped", "elapsed", "on_pause",
                       "on_resume", "paused_at", "best_times", "best_time", "new_best",
                       "previous_view", "difficulty", "level", "easy", "classic",
                       "pick", '{"action":"pick"', '{"row":0,"col":0}', "public",
                       "remaining", "total_pairs", "started_at", "selected"):
            self.assertIn(needle, text, needle)
        # no emoji / external resources promised
        self.assertNotIn("http", text)

    def test_quick_messages_are_tuple_pairs(self):
        messages = LinkMatchGame.quick_messages
        self.assertGreaterEqual(len(messages), 3)
        labels = set()
        for label, prompt in messages:
            self.assertIsInstance(label, str)
            self.assertIsInstance(prompt, str)
            self.assertTrue(label and prompt)
            labels.add(label)
        self.assertEqual(len(labels), len(messages))
        self.assertNotIn("http", " ".join(label + prompt for label, prompt in messages))

    def test_describe_action_for_pick_shuffle_hint_and_level(self):
        data = self.fresh("classic", seed=163)
        symbol = data["grid"][2][3]
        text = self.game.describe_action(data, json.dumps({"action": "pick", "row": 2, "col": 3}))
        self.assertIn(position(2, 3), text)
        self.assertIn(symbol, text)
        self.assertEqual(self.game.describe_action(data, '{"action":"shuffle"}'), "重排剩余图案")
        self.assertEqual(self.game.describe_action(data, '{"action":"hint"}'), "查看提示")
        level_text = self.game.describe_action(data, '{"action":"level","value":"easy"}')
        self.assertIn("轻松", level_text)
        self.assertIn("切换", level_text)
        self.assertIn("无效", self.game.describe_action(data, "not-a-command"))
        self.assertIn("无效", self.game.describe_action(data, None))
        data["grid"][0][0] = 0
        self.assertIn("空位", self.game.describe_action(data, '{"row":0,"col":0}'))

    def test_describe_action_reports_locked_level_attempts(self):
        data = self.fresh("classic", seed=164)
        self.assertEqual(self.game.describe_action(data, '{"action":"level","value":"easy"}'),
                         "切换到「轻松」难度（6×6）")
        self.pick(data, 0, 0)
        self.assertIn("锁定", self.game.describe_action(data, '{"action":"level","value":"easy"}'))

    def test_describe_action_tolerates_weird_data(self):
        for bad in (None, [], "x", {}, {"grid": "bad"}, {"difficulty": "nightmare"}):
            result = self.game.describe_action(bad, '{"row":0,"col":0}')
            self.assertIsInstance(result, str)
            result = self.game.describe_action(bad, '{"action":"shuffle"}')
            self.assertEqual(result, "重排剩余图案")
            result = self.game.describe_action(bad, '{"action":"level","value":"easy"}')
            self.assertIn("轻松", result)

    def test_scene_details_on_a_fresh_public_view(self):
        data = self.fresh("classic", seed=165)
        view = self.game.public(data)
        details = self.game.scene_details(view)
        self.assertIsInstance(details, dict)
        for key in ("summary", "progress", "remaining", "pairs_left", "matched_pairs",
                    "total_pairs", "moves", "elapsed", "difficulty", "difficulty_name",
                    "best_time", "new_best", "shuffle_count", "auto_shuffle_count",
                    "status", "outcome", "last_action", "hint"):
            self.assertIn(key, details, key)
        self.assertEqual(details["progress"], "0/32")
        self.assertEqual(details["remaining"], 64)
        self.assertEqual(details["pairs_left"], 32)
        self.assertEqual(details["matched_pairs"], 0)
        self.assertEqual(details["total_pairs"], 32)
        self.assertEqual(details["status"], "playing")
        self.assertEqual(details["outcome"], "")
        self.assertIsNone(details["best_time"])
        self.assertEqual(details["hint"], "")
        self.assertIn("8×8", details["summary"])
        self.assertIn("还剩 32/32 对", details["summary"])
        self.assertIn("64 张牌", details["summary"])
        self.assertIn("已走 0 步", details["summary"])
        self.assertIn("用时 0 秒", details["summary"])
        self.assertEqual(details["last_action"], "刚刚发好牌，还没有落子")

    def test_scene_details_after_a_removal_and_a_hint(self):
        data = self.fresh("easy", seed=166)
        pair = find_pairs(data["grid"])[0]
        self.play_pair(data, pair)
        self.game.hint(data)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["progress"], "1/18")
        self.assertEqual(details["remaining"], 34)
        self.assertEqual(details["pairs_left"], 17)
        self.assertEqual(details["matched_pairs"], 1)
        self.assertEqual(details["moves"], 1)
        self.assertIn("还剩 17/18 对", details["summary"])
        self.assertIn("提示：", details["summary"])
        self.assertIn("都是", details["hint"])
        self.assertIn("提示", details["last_action"])
        self.assertIn("第", details["last_action"])

    def test_scene_details_after_auto_shuffle(self):
        data = self.tiles(DEADLOCK_TILES)
        self.pick(data, 0, 0, rng=random.Random(1))
        self.pick(data, 0, 1, rng=random.Random(2))
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["auto_shuffle_count"], 1)
        self.assertIn("自动重排", details["last_action"])
        self.assertIn("已自动重排 1 次", details["summary"])

    def test_scene_details_after_win_and_stop(self):
        won = self.fresh("easy", seed=167)
        self.win_after(won, 8)
        details = self.game.scene_details(self.game.public(won))
        self.assertEqual(details["status"], "won")
        self.assertEqual(details["outcome"], "puzzle_win")
        self.assertTrue(details["new_best"])
        self.assertEqual(details["best_time"], 8)
        self.assertEqual(details["progress"], "18/18")
        self.assertIn("全部 18 对图案都消完啦", details["summary"])
        self.assertIn("用时 8 秒", details["summary"])
        self.assertIn("刷新", details["summary"])
        self.assertIn("全部过关", details["last_action"])

        stopped = self.fresh("easy", seed=167)
        self.concede(stopped)
        details = self.game.scene_details(self.game.public(stopped))
        self.assertEqual(details["status"], "stopped")
        self.assertEqual(details["outcome"], "stopped")
        self.assertIn("主动结束本局", details["summary"])

    def test_scene_details_tolerates_malformed_views(self):
        self.assertIsNone(self.game.scene_details(None))
        self.assertIsNone(self.game.scene_details("view"))
        for bad in ({}, {"difficulty": "nightmare"}, {"grid": "bad", "moves": "x"},
                    {"status": "weird", "remaining": True, "elapsed": -5},
                    {"difficulty": "easy", "grid": [["春"] * 6] * 6, "status": "won",
                     "best_times": {"easy": True}, "new_best": True}):
            details = self.game.scene_details(bad)
            self.assertIsInstance(details, dict, repr(bad))
            self.assertIsInstance(details["summary"], str)
            self.assertIn(details["status"], {"playing", "won", "stopped", "unknown"})
            self.assertIsInstance(details["progress"], str)

    def test_turn_objects_have_expected_shapes(self):
        data = self.fresh("classic", seed=168)
        for turn in (self.game.opening(data),
                     self.game.hint(data),
                     self.game.advance(data, "not json", self.rng)):
            self.assertIsInstance(turn, Turn)
            self.assertIsInstance(turn.facts, str)
            self.assertTrue(turn.facts)
            self.assertIsInstance(turn.feeling, str)
            self.assertIsInstance(turn.outcome, str)
        winning = self.finish(data)
        self.assertTrue(winning.finished)
        self.assertEqual(winning.outcome, "puzzle_win")
        self.assertTrue(winning.generated)


# ===========================================================================
# 12. End-to-end: hint-driven play, pause and every event type
# ===========================================================================
class EndToEndTests(LinkMatchCase):
    def test_hint_driven_solution_over_many_seeds_and_both_difficulties(self):
        for difficulty in DIFFICULTY_ORDER:
            for seed in (0, 1, 2, 3):
                game = LinkMatchGame(clock=self.clock)
                self.clock.now = 1000.0
                rng = random.Random(seed)
                data = (game.start({}, rng) if difficulty == "classic"
                        else game.restart({}, rng, {"difficulty": difficulty}))
                total = data["pairs_left"]
                guard = 0
                while data["status"] == "playing":
                    guard += 1
                    self.assertLess(guard, 200)
                    before = copy.deepcopy(data)
                    hint_turn = game.hint(data)
                    self.assertFalse(hint_turn.finished)
                    for key in ("grid", "remaining", "pairs_left", "moves", "selected"):
                        self.assertEqual(data[key], before[key], f"{difficulty}/{seed}/{key}")
                    hint = game.public(data)["hint"]
                    self.assertIsNotNone(hint)
                    first, second = hint["coordinates"]
                    self.assertEqual(data["grid"][first[0]][first[1]], hint["symbol"])
                    self.assertEqual(data["grid"][second[0]][second[1]], hint["symbol"])
                    self.assertIsNotNone(path(tuple(first), tuple(second), data["grid"]))
                    game.advance(data, {"action": "pick", "row": first[0], "col": first[1]}, rng)
                    self.clock.advance(1)
                    turn = game.advance(data, {"action": "pick", "row": second[0], "col": second[1]}, rng)
                    if data["status"] == "won":
                        self.assertTrue(turn.finished)
                        self.assertEqual(turn.outcome, "puzzle_win")
                view = game.public(data)
                self.assertEqual(view["status"], "won")
                self.assertEqual(view["remaining"], 0)
                self.assertEqual(view["moves"], total)
                self.assertEqual(view["matched_pairs"], total)
                # one second per pair, measured from the first pick to the win
                self.assertEqual(view["elapsed"], total)
                self.assertEqual(view["best_times"][difficulty], total)
                self.assertTrue(view["new_best"])
                self.assertEqual(view["last_event"]["type"], "win")
                self.assertIsNotNone(view["last_event"].get("path"))

    def test_pause_resume_in_the_middle_of_a_hint_driven_game(self):
        data = self.fresh("easy", seed=170)
        self.pick(data, 0, 0)
        self.clock.advance(3)
        self.game.on_pause(data, self.clock.now)
        self.clock.advance(100)
        self.game.on_resume(data, self.clock.now)
        self.pick(data, 0, 0)  # deselect; does not move the clock
        self.clock.advance(4)
        self.finish(data)
        elapsed = data["best_times"]["easy"]
        self.assertEqual(elapsed, 7)  # 3s before + 4s after; 100s pause excluded
        self.assertEqual(self.game.public(data)["elapsed"], 7)

    def test_a_full_game_emits_only_known_event_types(self):
        data = self.fresh("easy", seed=171)
        seen = set()
        for _ in range(20):
            pair = find_pairs(data["grid"])[0]
            self.play_pair(data, pair)
            seen.add(data["last_event"]["type"])
            self.assertTrue(set(self.game.public(data)["last_event"]).issubset(EVENT_KEYS))
            if data["status"] != "playing":
                break
        self.assertIn("win", seen)
        self.assertIn("remove", seen)
        for event_type in seen:
            self.assertIn(event_type, link_rules.EVENT_TYPES)

    def test_every_public_view_during_a_game_stays_serializable_and_consistent(self):
        data = self.fresh("classic", seed=172)
        guard = 0
        while data["status"] == "playing":
            guard += 1
            self.assertLess(guard, 100)
            pair = find_pairs(data["grid"])[0]
            self.play_pair(data, pair)
            view = self.game.public(data)
            self.assertEqual(set(view), PUBLIC_KEYS)
            self.assertEqual(view["remaining"],
                             sum(1 for row in view["grid"] for cell in row if cell))
            self.assertEqual(view["pairs_left"], view["remaining"] // 2)
            self.assertEqual(view["matched_pairs"], view["total_pairs"] - view["pairs_left"])
            self.assertEqual(view["matched_pairs"] + view["pairs_left"], view["total_pairs"])
            json.dumps(view, ensure_ascii=False)
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["moves"], 32)


# ===========================================================================
# 13. Audit task-39: best-time upper bound, corrupt timestamps, stop state
# ===========================================================================
class BestTimeCapTests(LinkMatchCase):
    """A win must never store a best_times value outside [1, 86400]."""

    def test_cap_is_24_hours(self):
        self.assertEqual(MAX_BEST_TIME, 86400)
        self.assertEqual(MAX_BEST_TIME, 24 * 60 * 60)

    def test_win_at_exactly_the_cap_records_86400(self):
        data = self.fresh("easy", seed=200)
        final = self.win_after(data, MAX_BEST_TIME)
        self.assertTrue(final.finished)
        self.assertEqual(final.outcome, "puzzle_win")
        self.assertEqual(self.game.public(data)["elapsed"], MAX_BEST_TIME)
        self.assertEqual(data["best_times"], {"easy": MAX_BEST_TIME, "classic": None})
        self.assertTrue(data["new_best"])
        self.assertTrue(self.game._data_ok(data))
        view = self.game.public(data)
        self.assertEqual(view["best_time"], MAX_BEST_TIME)
        self.assertEqual(view["best_times"]["easy"], MAX_BEST_TIME)
        self.assertTrue(view["new_best"])
        self.assertTrue(view["last_event"]["new_best"])
        self.assertIn(f"用时 {MAX_BEST_TIME} 秒", final.facts)
        self.assertIn(f"刷新「轻松」最佳用时：{MAX_BEST_TIME} 秒", final.facts)
        details = self.game.scene_details(view)
        self.assertEqual(details["best_time"], MAX_BEST_TIME)
        self.assertTrue(details["new_best"])
        json.dumps(view, ensure_ascii=False)

    def test_win_beyond_the_cap_records_86400_not_the_elapsed_time(self):
        data = self.fresh("easy", seed=201)
        elapsed = MAX_BEST_TIME + 1
        final = self.win_after(data, elapsed)
        self.assertTrue(final.finished)
        view = self.game.public(data)
        self.assertEqual(view["elapsed"], elapsed)            # real elapsed is reported
        self.assertEqual(view["best_time"], MAX_BEST_TIME)    # the record is clamped
        self.assertEqual(data["best_times"], {"easy": MAX_BEST_TIME, "classic": None})
        self.assertTrue(data["new_best"])
        self.assertTrue(self.game._data_ok(data))             # was False before the fix
        self.assertTrue(view["new_best"])
        self.assertTrue(view["last_event"]["new_best"])
        self.assertIn(f"用时 {elapsed} 秒", final.facts)
        self.assertIn(f"刷新「轻松」最佳用时：{MAX_BEST_TIME} 秒", final.facts)
        details = self.game.scene_details(view)
        self.assertEqual(details["best_time"], MAX_BEST_TIME)
        self.assertTrue(details["new_best"])
        self.assertIn("刷新", details["summary"])
        self.assertIn(str(MAX_BEST_TIME), details["summary"])
        json.dumps(view, ensure_ascii=False)

    def test_far_over_the_cap_still_produces_a_valid_persistable_state(self):
        data = self.fresh("easy", seed=202)
        elapsed = MAX_BEST_TIME * 1000 + 7
        final = self.win_after(data, elapsed)
        self.assertTrue(final.finished)
        self.assertEqual(data["best_times"], {"easy": MAX_BEST_TIME, "classic": None})
        self.assertTrue(self.game._data_ok(data))
        # A persisted/reloaded copy behaves exactly like the in-memory state.
        restored = json.loads(json.dumps(data, ensure_ascii=False))
        self.assertTrue(self.game._data_ok(restored))
        view = self.game.public(restored)
        self.assertEqual(view["best_time"], MAX_BEST_TIME)
        self.assertEqual(view["elapsed"], elapsed)
        self.assertTrue(view["new_best"])
        # Post-win hint / advance / concede stay harmless and consistent.
        self.assertFalse(self.game.hint(restored).finished)
        self.assertFalse(self.game.advance(restored, '{"row":0,"col":0}', self.rng).finished)
        conceded = self.game.concede(restored)
        self.assertTrue(conceded.finished)
        self.assertEqual(conceded.outcome, "puzzle_win")
        self.assertTrue(self.game._data_ok(restored))
        self.assertEqual(self.game.public(restored), view)

    def test_capped_record_does_not_beat_an_existing_86400_record(self):
        data = self.game.restart({}, random.Random(203),
                                 {"difficulty": "easy",
                                  "best_times": {"easy": MAX_BEST_TIME, "classic": None}})
        final = self.win_after(data, MAX_BEST_TIME + 500)
        self.assertTrue(final.finished)
        self.assertEqual(data["best_times"], {"easy": MAX_BEST_TIME, "classic": None})
        self.assertFalse(data["new_best"])
        self.assertTrue(self.game._data_ok(data))
        view = self.game.public(data)
        self.assertFalse(view["new_best"])
        self.assertEqual(view["best_time"], MAX_BEST_TIME)
        self.assertIn("没有刷新纪录", final.facts)
        self.assertIn(f"最佳用时仍是 {MAX_BEST_TIME} 秒", final.facts)

    def test_win_one_second_under_the_cap_is_an_ordinary_record(self):
        data = self.fresh("easy", seed=204)
        self.win_after(data, MAX_BEST_TIME - 1)
        self.assertEqual(data["best_times"]["easy"], MAX_BEST_TIME - 1)
        self.assertTrue(data["new_best"])
        self.assertTrue(self.game._data_ok(data))
        self.assertEqual(self.game.public(data)["best_time"], MAX_BEST_TIME - 1)

    def test_restart_accepts_the_capped_record_but_rejects_values_above_it(self):
        view = self.game.public(self.fresh("easy", seed=205))
        view["best_times"] = {"easy": MAX_BEST_TIME, "classic": MAX_BEST_TIME + 1}
        fresh = self.game.restart({}, random.Random(206), view)
        self.assertEqual(fresh["best_times"], {"easy": MAX_BEST_TIME, "classic": None})
        self.assertTrue(self.game._data_ok(fresh))
        # A legacy/forged record above the cap is dropped, not carried over.
        forged = {"difficulty": "easy", "best_times": {"easy": MAX_BEST_TIME + 1,
                                                        "classic": MAX_BEST_TIME * 2}}
        fresh = self.game.restart({}, random.Random(207), forged)
        self.assertEqual(fresh["best_times"], NO_RECORDS)


class CorruptTimestampTests(LinkMatchCase):
    """Huge int timestamps in a damaged save must never raise OverflowError."""

    HUGE = 10 ** 400

    def assert_public_safe(self, data):
        try:
            view = self.game.public(data)
        except Exception as error:  # noqa: BLE001 - the test should show what escaped
            self.fail(f"public() raised {type(error).__name__}: {error}")
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertIn(view["status"], STATUSES)
        self.assertIsInstance(view["elapsed"], int)
        payload = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("Infinity", payload)
        self.assertNotIn("NaN", payload)
        self.assertEqual(json.loads(payload), view)
        return view

    def test_is_timestamp_accepts_huge_ints_and_rejects_bools_and_non_finite_floats(self):
        self.assertTrue(link_rules._is_timestamp(self.HUGE))
        self.assertTrue(link_rules._is_timestamp(-self.HUGE))
        self.assertTrue(link_rules._is_timestamp(0))
        self.assertTrue(link_rules._is_timestamp(1000))
        self.assertTrue(link_rules._is_timestamp(1000.5))
        self.assertFalse(link_rules._is_timestamp(True))
        self.assertFalse(link_rules._is_timestamp(False))
        self.assertFalse(link_rules._is_timestamp(float("inf")))
        self.assertFalse(link_rules._is_timestamp(float("-inf")))
        self.assertFalse(link_rules._is_timestamp(float("nan")))
        for bad in (None, "1000", [], {}, object()):
            self.assertFalse(link_rules._is_timestamp(bad), repr(bad))
        # The arithmetic helper maps overflowing ints to None instead of raising.
        self.assertIsNone(link_rules._timestamp_float(self.HUGE))
        self.assertIsNone(link_rules._timestamp_float(-self.HUGE))
        self.assertEqual(link_rules._timestamp_float(1000), 1000.0)
        self.assertIsNone(link_rules._timestamp_float(True))

    def test_elapsed_tolerates_each_huge_int_timestamp_field(self):
        for field in ("started_at", "ended_at", "paused_at"):
            data = self.fresh("easy", seed=210)
            data[field] = self.HUGE
            self.assertEqual(self.game._elapsed(data), 0, field)
            self.assertEqual(self.assert_public_safe(data)["elapsed"], 0, field)
        # A valid start with corrupt pause/end markers still counts normally.
        data = self.fresh("easy", seed=211)
        data["started_at"] = 1000.0
        data["paused_at"] = self.HUGE
        data["ended_at"] = self.HUGE
        self.clock.now = 1000.0
        self.assertEqual(self.game._elapsed(data), 0)
        self.clock.now = 1042.0
        self.assertEqual(self.game._elapsed(data), 42)
        view = self.assert_public_safe(data)
        self.assertEqual(view["elapsed"], 42)
        self.assertTrue(view["started"])
        self.assertEqual(view["started_at"], 1000.0)

    def test_public_survives_each_huge_int_timestamp_field(self):
        for field in ("started_at", "ended_at", "paused_at"):
            data = self.fresh("easy", seed=212)
            data[field] = self.HUGE
            view = self.assert_public_safe(data)
            self.assertEqual(view["status"], "playing")
            self.assertEqual(view["elapsed"], 0)
            self.assertIsNone(view["started_at"])   # unrepresentable -> sanitised
            self.assertFalse(view["started"])
            details = self.game.scene_details(view)
            self.assertEqual(details["status"], "playing")
            self.assertEqual(details["elapsed"], 0)

    def test_public_with_all_timestamps_huge_does_not_leak_the_huge_int(self):
        data = self.fresh("classic", seed=213)
        data["started_at"] = self.HUGE
        data["ended_at"] = self.HUGE
        data["paused_at"] = self.HUGE
        data["status"] = "won"
        data["grid"] = [[0] * 8 for _ in range(8)]
        data["remaining"] = 0
        data["pairs_left"] = 0
        data["matched_pairs"] = 32
        data["selected"] = None
        view = self.assert_public_safe(data)
        self.assertEqual(view["status"], "won")
        self.assertEqual(view["elapsed"], 0)
        dumped = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("1" + "0" * 400, dumped)
        self.assertTrue(self.game._data_ok(data))
        self.assertTrue(self.game.hint(data).facts)
        self.assertFalse(self.game.advance(data, '{"row":0,"col":0}', self.rng).finished)
        conceded = self.game.concede(data)
        self.assertTrue(conceded.finished)
        self.assertEqual(conceded.outcome, "puzzle_win")

    def test_hint_survives_each_huge_int_timestamp_field(self):
        for field in ("started_at", "ended_at", "paused_at"):
            data = self.fresh("classic", seed=214)
            data[field] = self.HUGE
            self.assertTrue(self.game._data_ok(data), field)
            turn = self.game.hint(data)
            self.assertFalse(turn.finished, field)
            self.assertIn("提示", turn.facts, field)
            view = self.assert_public_safe(data)
            self.assertIsNotNone(view["hint"], field)
            self.assertEqual(view["elapsed"], 0, field)

    def test_concede_survives_each_huge_int_timestamp_field(self):
        for field in ("started_at", "ended_at", "paused_at"):
            data = self.fresh("classic", seed=215)
            data[field] = self.HUGE
            turn = self.game.concede(data)
            self.assertTrue(turn.finished, field)
            self.assertEqual(turn.outcome, "stopped", field)
            self.assertEqual(data["status"], "stopped", field)
            self.assertTrue(self.game._data_ok(data), field)
            view = self.assert_public_safe(data)
            self.assertEqual(view["status"], "stopped", field)
            self.assertEqual(view["outcome"], "stopped", field)
            self.assertEqual(view["elapsed"], 0, field)
            details = self.game.scene_details(view)
            self.assertEqual(details["status"], "stopped", field)
            self.assertIn("主动结束本局", details["summary"], field)

    def test_advance_with_huge_int_timestamps_repairs_the_clock_and_stays_playable(self):
        data = self.fresh("easy", seed=216)
        data["started_at"] = self.HUGE
        data["paused_at"] = self.HUGE
        data["ended_at"] = self.HUGE
        self.assertTrue(self.game._data_ok(data))
        pair = find_pairs(data["grid"])[0]
        (r1, c1), (r2, c2) = pair["coordinates"]
        first = self.pick(data, r1, c1)
        self.assertFalse(first.finished)
        self.assertEqual(data["selected"], {"row": r1, "col": c1})
        self.assertEqual(data["started_at"], 1000.0)   # first legal pick repairs the clock
        self.assertEqual(data["moves"], 0)
        view = self.assert_public_safe(data)
        self.assertTrue(view["started"])
        self.assertEqual(view["started_at"], 1000.0)
        self.assertEqual(view["elapsed"], 0)           # huge pause/end markers ignored
        self.assertEqual(view["selected"], {"row": r1, "col": c1})
        self.clock.advance(5)
        self.assertEqual(self.assert_public_safe(data)["elapsed"], 5)
        second = self.pick(data, r2, c2)
        self.assertFalse(second.finished)
        self.assertEqual(data["remaining"], 34)
        self.assertEqual(data["moves"], 1)
        self.assertTrue(self.game._data_ok(data))

    def test_advance_with_huge_paused_or_ended_marker_still_counts_normally(self):
        for field in ("paused_at", "ended_at"):
            self.clock.now = 1000.0
            data = self.fresh("classic", seed=217)
            pair = find_pairs(data["grid"])[0]
            (r1, c1), (r2, c2) = pair["coordinates"]
            data[field] = self.HUGE
            self.pick(data, r1, c1)
            self.assertEqual(data["started_at"], 1000.0, field)
            self.assertTrue(self.assert_public_safe(data)["started"], field)
            self.clock.advance(3)
            self.assertEqual(self.assert_public_safe(data)["elapsed"], 3, field)
            self.pick(data, r2, c2)
            self.assertEqual(data["remaining"], 62, field)
            self.assertTrue(self.game._data_ok(data), field)

    def test_win_after_huge_int_timestamps_still_records_a_valid_best_time(self):
        data = self.fresh("easy", seed=218)
        data["started_at"] = self.HUGE
        data["paused_at"] = self.HUGE
        data["ended_at"] = self.HUGE
        final = self.finish(data)
        self.assertTrue(final.finished)
        self.assertEqual(data["status"], "won")
        self.assertTrue(self.game._data_ok(data))
        self.assertEqual(data["best_times"], {"easy": 1, "classic": None})
        view = self.assert_public_safe(data)
        self.assertEqual(view["status"], "won")
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertTrue(view["new_best"])
        self.assertIsInstance(view["elapsed"], int)
        self.assertGreaterEqual(view["elapsed"], 0)
        details = self.game.scene_details(view)
        self.assertEqual(details["status"], "won")
        self.assertTrue(details["new_best"])

    def test_on_pause_and_resume_ignore_huge_int_timestamps(self):
        data = self.fresh("classic", seed=219)
        self.pick(data, 0, 0)
        self.assertEqual(data["started_at"], 1000.0)
        # A corrupt pause marker is ignored for elapsed and overwritten by a real pause.
        data["paused_at"] = self.HUGE
        self.assertEqual(self.game._elapsed(data), 0)
        self.clock.advance(4)
        self.assertEqual(self.game._elapsed(data), 4)
        self.game.on_pause(data, 1004.0)
        self.assertEqual(data["paused_at"], 1004.0)
        self.clock.advance(30)
        self.assertEqual(self.game._elapsed(data), 4)
        self.game.on_resume(data, 1034.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1030.0)
        self.clock.advance(2)
        self.assertEqual(self.game._elapsed(data), 6)

    def test_on_pause_with_huge_int_now_or_started_is_a_safe_noop(self):
        data = self.fresh("easy", seed=220)
        self.pick(data, 0, 0)
        self.game.on_pause(data, self.HUGE)
        self.assertIsNone(data["paused_at"])
        data["started_at"] = self.HUGE
        self.game.on_pause(data, 1010.0)
        self.assertIsNone(data["paused_at"])
        # An unusable old marker is replaced by a valid pause timestamp.
        data["started_at"] = 1000.0
        data["paused_at"] = self.HUGE
        self.game.on_pause(data, 1010.0)
        self.assertEqual(data["paused_at"], 1010.0)

    def test_on_resume_drops_or_keeps_corrupt_markers_without_raising(self):
        data = self.fresh("easy", seed=221)
        self.pick(data, 0, 0)
        data["paused_at"] = self.HUGE
        self.game.on_resume(data, 1200.0)
        self.assertIsNone(data["paused_at"])            # unrepresentable marker dropped
        self.assertEqual(data["started_at"], 1000.0)    # no shift without a usable marker
        # Huge started_at: resume cannot shift it, but still clears the marker.
        data["started_at"] = self.HUGE
        data["paused_at"] = 1010.0
        self.game.on_resume(data, 1050.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], self.HUGE)
        # Invalid "now" keeps a valid marker waiting, just like before.
        data["started_at"] = 1000.0
        data["paused_at"] = 1010.0
        self.game.on_resume(data, self.HUGE)
        self.assertEqual(data["paused_at"], 1010.0)
        self.assertEqual(data["started_at"], 1000.0)

    def test_huge_timestamps_in_a_real_game_only_degrade_the_clock(self):
        data = self.fresh("classic", seed=222)
        pair = find_pairs(data["grid"])[0]
        (r1, c1), (r2, c2) = pair["coordinates"]
        data["started_at"] = self.HUGE
        self.pick(data, r1, c1)
        self.assertEqual(data["started_at"], 1000.0)
        self.clock.advance(8)
        self.pick(data, r2, c2)
        self.assertEqual(data["remaining"], 62)
        self.assertEqual(self.assert_public_safe(data)["elapsed"], 8)
        # The hint, a shuffle and a win keep working on the repaired state.
        self.assertIn("提示", self.game.hint(data).facts)
        self.assertEqual(data["last_event"]["type"], "hint")
        self.pick(data, r1, c1) if data["grid"][r1][c1] else None
        self.assertTrue(self.game._data_ok(data))
        final = self.finish(data)
        self.assertTrue(final.finished)
        self.assertEqual(data["status"], "won")
        self.assertTrue(self.game._data_ok(data))
        self.assertEqual(data["best_times"]["classic"], 8)


class StopStateRegressionTests(LinkMatchCase):
    """Shared stop/expire now calls concede(); a stopped round stays valid."""

    def test_concede_yields_a_valid_stopped_state_that_data_ok_accepts(self):
        data = self.fresh("classic", seed=230)
        pair = find_pairs(data["grid"])[0]
        self.play_pair(data, pair)
        row, col = next((r, c) for r in range(8) for c in range(8) if data["grid"][r][c])
        self.pick(data, row, col)
        self.assertEqual(data["selected"], {"row": row, "col": col})
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertIsNone(data["selected"])
        self.assertTrue(self.game._data_ok(data))
        # A stopped round rejects further moves without changing the state.
        snapshot = copy.deepcopy(data)
        self.game.advance(data, '{"action":"shuffle"}', self.rng)
        self.game.advance(data, json.dumps({"action": "pick", "row": row, "col": col}), self.rng)
        self.assertEqual(data, snapshot)

    def test_public_after_stop_reports_stopped_and_is_json_serializable(self):
        data = self.fresh("classic", seed=231)
        pair = find_pairs(data["grid"])[0]
        self.play_pair(data, pair)
        self.clock.advance(5)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        view = self.game.public(data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertTrue(view["finished"])
        self.assertFalse(view["new_best"])
        self.assertEqual(view["remaining"], 62)
        self.assertEqual(view["pairs_left"], 31)
        self.assertEqual(view["moves"], 1)
        self.assertEqual(view["elapsed"], 5)
        self.assertIsNone(view["selected"])
        self.assertIsNone(view["best_time"])
        self.assertEqual(view["best_times"], NO_RECORDS)
        payload = json.dumps(view, ensure_ascii=False)
        self.assertEqual(json.loads(payload), view)
        # Elapsed stays frozen after the stop.
        self.clock.advance(100)
        self.assertEqual(self.game.public(data)["elapsed"], 5)

    def test_scene_details_after_stop_does_not_describe_an_ongoing_game(self):
        data = self.fresh("classic", seed=232)
        pair = find_pairs(data["grid"])[0]
        self.play_pair(data, pair)
        self.game.concede(data)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["status"], "stopped")
        self.assertEqual(details["outcome"], "stopped")
        self.assertTrue(details["summary"].startswith("连连看（8×8，「经典」难度）：已主动结束本局"))
        self.assertNotIn("进行中", details["summary"])
        self.assertNotIn("当前难度最佳用时", details["summary"])
        self.assertNotIn("最近动作", details["summary"])
        self.assertEqual(details["progress"], "1/32")
        self.assertEqual(details["remaining"], 62)
        self.assertEqual(details["pairs_left"], 31)
        self.assertEqual(details["last_action"], "主动结束了本局")
        json.dumps(details, ensure_ascii=False)

    def test_scene_details_right_after_concede_without_any_pick(self):
        data = self.fresh("easy", seed=233)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["elapsed"], 0)
        details = self.game.scene_details(view)
        self.assertEqual(details["status"], "stopped")
        self.assertEqual(details["outcome"], "stopped")
        self.assertIn("已主动结束本局", details["summary"])
        self.assertNotIn("进行中", details["summary"])
        self.assertEqual(details["last_action"], "主动结束了本局")
        self.assertTrue(self.game._data_ok(data))
        self.assertEqual(json.loads(json.dumps(view, ensure_ascii=False)), view)

    def test_stopping_a_paused_round_settles_to_stopped_with_the_frozen_clock(self):
        data = self.fresh("classic", seed=237)
        pair = find_pairs(data["grid"])[0]
        self.play_pair(data, pair)
        self.clock.advance(10)             # 1010
        self.game.on_pause(data, 1010.0)
        self.clock.advance(50)             # 1060, paused
        self.assertEqual(self.game.public(data)["elapsed"], 10)
        turn = self.game.concede(data)     # shared stop/expire while paused
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertTrue(self.game._data_ok(data))
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["elapsed"], 10)   # pause marker still freezes the clock
        self.clock.advance(500)
        self.assertEqual(self.game.public(data)["elapsed"], 10)
        details = self.game.scene_details(view)
        self.assertEqual(details["status"], "stopped")
        self.assertIn("已主动结束本局", details["summary"])
        self.assertNotIn("进行中", details["summary"])
        self.assertEqual(json.loads(json.dumps(view, ensure_ascii=False)), view)

    def test_stopped_state_survives_a_persist_reload_round_trip(self):
        data = self.fresh("easy", seed=234)
        self.play_pair(data, find_pairs(data["grid"])[0])
        self.clock.advance(7)
        self.game.concede(data)
        before = self.game.public(data)
        restored = json.loads(json.dumps(data, ensure_ascii=False))
        self.assertTrue(self.game._data_ok(restored))
        self.assertEqual(self.game.public(restored), before)
        # Actions after reload stay harmless rejections with the stopped outcome.
        self.assertIn("收起来", self.game.advance(restored, '{"action":"shuffle"}', self.rng).facts)
        self.assertIn("收起来", self.game.hint(restored).facts)
        again = self.game.concede(restored)
        self.assertTrue(again.finished)
        self.assertEqual(again.outcome, "stopped")
        self.assertEqual(restored["status"], "stopped")
        self.assertEqual(self.game.public(restored), before)
        freshly = self.game.restart({}, random.Random(235), before)
        self.assertEqual(freshly["status"], "playing")
        self.assertEqual(freshly["difficulty"], "easy")
        self.assertEqual(freshly["best_times"], NO_RECORDS)
        self.assertEqual(freshly["remaining"], 36)
        self.assertTrue(self.game._data_ok(freshly))

    def test_data_ok_accepts_stopped_with_and_without_optional_fields(self):
        data = self.fresh("classic", seed=236)
        self.play_pair(data, find_pairs(data["grid"])[0])
        self.game.concede(data)
        self.assertTrue(self.game._data_ok(data))
        for key in ("paused_at", "ended_at", "hint", "new_best", "last_event"):
            legacy = copy.deepcopy(data)
            legacy.pop(key, None)
            self.assertTrue(self.game._data_ok(legacy), key)
            view = self.game.public(legacy)
            self.assertEqual(view["status"], "stopped", key)
            self.assertEqual(view["outcome"], "stopped", key)
            self.assertTrue(view["finished"], key)
            self.assertEqual(view["remaining"], 62, key)
            json.dumps(view, ensure_ascii=False)
        # A legacy save with a partial best_times map is still view-safe.
        legacy = copy.deepcopy(data)
        legacy["best_times"] = {"easy": None}
        view = self.game.public(legacy)
        self.assertEqual(view["best_times"], NO_RECORDS)
        self.assertEqual(view["status"], "stopped")
        self.assertFalse(self.game._data_ok(legacy))
        # Missing timing keys do not crash the shared-concede path either.
        trimmed = copy.deepcopy(data)
        trimmed.pop("paused_at", None)
        trimmed.pop("ended_at", None)
        turn = self.game.concede(trimmed)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertTrue(self.game._data_ok(trimmed))


if __name__ == "__main__":
    unittest.main()
