"""Rules, unique-solution bank, views, timing, hints, best times and copy for Sudoku.

Run from the repository root::

    python -m unittest discover -s tests -p "test_sudoku.py" -q

Only the standard library is used.  ``independent_solutions`` below is a
deliberately separate set-based solver (the backend uses bitmasks); every
embedded puzzle is checked with it, so "unique solution" does not rely on the
implementation it is meant to validate.
"""

import copy
import json
import math
import random
import sys
import time
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.game_api import PUZZLE_GAMES, Game, Turn
from astrbot_plugin_play_together.sudoku import (
    CLUE_RANGE,
    DEFAULT_DIFFICULTY,
    DIFFICULTIES,
    DIFFICULTY_ORDER,
    MAX_BEST_TIME,
    MAX_HISTORY,
    MAX_PAYLOAD,
    MIN_BEST_TIME,
    PUZZLE_BANK,
    STATUSES,
    SudokuGame,
    _hint_view,
    _is_timestamp,
    _span,
    _state_ok,
    count_solutions,
    difficulty_name,
    parse_payload,
    resolve_difficulty,
    solve_puzzle,
    validate_bank,
)

# --------------------------------------------------------------------------- #
# Independent reference solver
# --------------------------------------------------------------------------- #


def _box_of(row, col, size, box_rows, box_cols):
    return (row // box_rows) * (size // box_cols) + col // box_cols


def independent_solutions(puzzle, size, box_rows, box_cols, limit=2):
    """List up to *limit* solutions, using sets/lists only (no backend helper)."""
    grid = list(puzzle)
    if len(grid) != size * size:
        raise ValueError("wrong length")
    rows = [set() for _ in range(size)]
    cols = [set() for _ in range(size)]
    boxes = [set() for _ in range(size)]
    for index, value in enumerate(grid):
        if value == 0:
            continue
        if not 1 <= value <= size:
            return []
        row, col = divmod(index, size)
        box = _box_of(row, col, size, box_rows, box_cols)
        if value in rows[row] or value in cols[col] or value in boxes[box]:
            return []
        rows[row].add(value)
        cols[col].add(value)
        boxes[box].add(value)
    solutions = []

    def search():
        best = None
        best_options = None
        for index, value in enumerate(grid):
            if value:
                continue
            row, col = divmod(index, size)
            box = _box_of(row, col, size, box_rows, box_cols)
            options = [digit for digit in range(1, size + 1)
                       if digit not in rows[row] and digit not in cols[col]
                       and digit not in boxes[box]]
            if not options:
                return
            if best is None or len(options) < len(best_options):
                best, best_options = index, options
                if len(options) == 1:
                    break
        if best is None:
            solutions.append(list(grid))
            return
        row, col = divmod(best, size)
        box = _box_of(row, col, size, box_rows, box_cols)
        for digit in best_options:
            grid[best] = digit
            rows[row].add(digit)
            cols[col].add(digit)
            boxes[box].add(digit)
            search()
            grid[best] = 0
            rows[row].remove(digit)
            cols[col].remove(digit)
            boxes[box].remove(digit)
            if len(solutions) >= limit:
                return

    search()
    return solutions


def assert_complete_valid_grid(testcase, solution, size, box_rows, box_cols):
    testcase.assertEqual(len(solution), size * size)
    testcase.assertTrue(all(type(value) is int and 1 <= value <= size for value in solution))
    target = set(range(1, size + 1))
    for row in range(size):
        testcase.assertEqual(set(solution[row * size:(row + 1) * size]), target)
    for col in range(size):
        testcase.assertEqual({solution[row * size + col] for row in range(size)}, target)
    for box_row in range(0, size, box_rows):
        for box_col in range(0, size, box_cols):
            box = {solution[(box_row + dr) * size + box_col + dc]
                   for dr in range(box_rows) for dc in range(box_cols)}
            testcase.assertEqual(box, target)


def _decode(text):
    return [0 if ch in "0." else int(ch) for ch in text]


# --------------------------------------------------------------------------- #
# Shared fixtures
# --------------------------------------------------------------------------- #


class FakeClock:
    def __init__(self, start=1000.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class RecordingRng:
    """Deterministic rng that records each candidate list passed to choice()."""

    def __init__(self, pick="last"):
        self.pick = pick
        self.calls = []

    def choice(self, seq):
        seq = list(seq)
        self.calls.append(seq)
        if self.pick == "last":
            return seq[-1]
        if self.pick == "first":
            return seq[0]
        return self.pick


class ExplodingRng:
    def choice(self, seq):
        raise RuntimeError("rng must not be called here")


def make_game(start=1000.0):
    clock = FakeClock(start)
    return SudokuGame(clock=clock), clock


def fresh_state(difficulty=DEFAULT_DIFFICULTY, best_times=None, clock=None):
    """A deterministic, well-formed state made straight from bank entry #1."""
    game = SudokuGame(clock=clock if clock is not None else FakeClock(1000.0))
    entry = PUZZLE_BANK[difficulty][0]
    return game, game._state_from_entry(entry, best_times)


def _peer_indices(state, index):
    size = state["size"]
    row, col = divmod(index, size)
    box_rows, box_cols = state["box_rows"], state["box_cols"]
    box = _box_of(row, col, size, box_rows, box_cols)
    return [other for other in range(size * size)
            if other != index and (
                other // size == row or other % size == col
                or _box_of(other // size, other % size, size, box_rows, box_cols) == box)]


def find_nonconflicting_wrong(state):
    """Return (row, col, value) for a wrong value that does not clash with peers."""
    size = state["size"]
    board = state["board"]
    solution = state["solution"]
    for index, current in enumerate(board):
        if current:
            continue
        peer_values = {board[other] for other in _peer_indices(state, index) if board[other]}
        for value in range(1, size + 1):
            if value != solution[index] and value not in peer_values:
                row, col = divmod(index, size)
                return row, col, value
    raise AssertionError("no non-conflicting wrong value available")


def find_conflicting_move(state):
    """Return (row, col, value) whose value already sits in a peer cell."""
    size = state["size"]
    board = state["board"]
    for index, current in enumerate(board):
        if current:
            continue
        existing = sorted({board[other] for other in _peer_indices(state, index) if board[other]})
        for value in existing:
            if value != state["solution"][index]:
                row, col = divmod(index, size)
                return row, col, value
    raise AssertionError("no conflicting move available")


def first_empty(state):
    index = state["board"].index(0)
    return divmod(index, state["size"])


def fill_correct(game, clock, state, rotate=False):
    """Fill every empty cell with its solution value; return the final Turn."""
    size = state["size"]
    last = None
    empties = [index for index, value in enumerate(state["board"]) if value == 0]
    if rotate:
        empties = empties[1:] + empties[:1]
    for index in empties:
        clock.advance(0.6)
        row, col = divmod(index, size)
        last = game.advance(state, {"action": "set", "row": row, "col": col,
                                    "value": state["solution"][index]}, None)
    return last


PUBLIC_KEYS = {
    "rows", "cols", "size", "box_rows", "box_cols", "difficulty", "difficulty_name",
    "difficulty_locked", "difficulties", "clues", "total", "filled", "empty",
    "puzzle", "board", "given", "wrong", "elapsed", "started", "started_at",
    "status", "finished", "completed", "outcome", "attempts", "mistakes", "hint",
    "best_time", "best_times", "new_best", "undo_available", "last_move", "last_event",
}
FORBIDDEN_PUBLIC_KEYS = {
    "solution", "history", "puzzle_id", "hint_count", "event_seq", "paused_at",
    "ended_at", "settings", "rng", "solver", "solutions",
}
DIFFICULTY_PUBLIC_KEYS = {"id", "name", "size", "box_rows", "box_cols", "clues", "best_time"}
EVENT_PUBLIC_KEYS = {"seq", "type", "row", "col", "value", "correct", "new_best", "difficulty"}
MOVE_PUBLIC_KEYS = {"kind", "row", "col", "value"}
REQUIRED_ALIASES = {"sudoku", "数独", "九宫格数独", "数独游戏"}

BAD_PAYLOADS = (
    "", "   ", "abc", "null", "true", "false", "0", "40", "[]", "[1, 2]", "{}", "NaN", "Infinity",
    "nul", "undefined", '{"action": "set", "row": 0, "col": 0, "value": 1} trailing',
    '{"action": "set", "row": 0, "col": 0, "value": 1,}',
    '{"action": "set", "row": 0, "col": 0, "value": 1',
    '{"action": "set", "row": 0, "col": 0, "value": 1}\n{"action": "undo"}',
    '{"action": "set", "row": 0, "col": 0, "value": 1}{"action": "undo"}',
    # booleans / floats / strings / nulls / containers in numeric positions
    '{"action": "set", "row": true, "col": 0, "value": 1}',
    '{"action": "set", "row": 0, "col": false, "value": 1}',
    '{"action": "set", "row": 0, "col": 0, "value": true}',
    '{"action": "set", "row": 0, "col": 0, "value": false}',
    '{"action": "set", "row": 0, "col": 0, "value": null}',
    '{"action": "set", "row": 0, "col": 0, "value": 1.0}',
    '{"action": "set", "row": 0, "col": 0, "value": 2.5}',
    '{"action": "set", "row": 0, "col": 0, "value": "1"}',
    '{"action": "set", "row": 0.0, "col": 0, "value": 1}',
    '{"action": "set", "row": "0", "col": 0, "value": 1}',
    '{"action": "set", "row": [0], "col": 0, "value": 1}',
    '{"action": "set", "row": {"a": 0}, "col": 0, "value": 1}',
    '{"action": "set", "row": 0, "col": 0, "value": [1]}',
    '{"action": "erase", "row": true, "col": 0}',
    '{"action": "erase", "row": 0, "col": "0"}',
    '{"action": "erase", "row": 0, "col": 1.0}',
    # missing pieces
    '{"action": "set", "row": 0, "col": 0}',
    '{"action": "set", "row": 0, "value": 1}',
    '{"action": "set", "col": 0, "value": 1}',
    '{"action": "set", "row": 0, "col": 0, "value": 1, "extra": 1}',
    '{"row": 0, "col": 0}',
    '{"value": 1}',
    '{"action": "erase", "row": 0}',
    '{"action": "erase", "col": 0}',
    '{"action": "erase", "row": 0, "col": 0, "value": 1}',
    '{"action": "erase", "row": 0, "col": 0, "extra": 1}',
    '{"action": "undo", "row": 0, "col": 0}',
    '{"action": "undo", "value": 1}',
    '{"action": "reset", "row": 0}',
    '{"action": "reset", "value": "classic"}',
    # unknown / wrong-case actions
    '{"action": "open", "row": 0, "col": 0, "value": 1}',
    '{"action": "SET", "row": 0, "col": 0, "value": 1}',
    '{"action": "fill", "row": 0, "col": 0, "value": 1}',
    '{"action": "hint"}',
    '{"action": "concede"}',
    '{"action": "solve"}',
    '{"action": "REDO"}',
    '{"action": "LEVEL", "value": "easy"}',
    '{"action": ["set"], "row": 0, "col": 0, "value": 1}',
    '{"action": null, "row": 0, "col": 0, "value": 1}',
    '{"action": "set", "type": "set", "row": 0, "col": 0, "value": 1}',
    '{"action": "undo", "op": "undo"}',
    '{"action": "set", "op": "undo", "row": 0, "col": 0, "value": 1}',
    # level payload shapes
    '{"action": "level"}',
    '{"action": "level", "value": "nightmare"}',
    '{"action": "level", "value": "Easy"}',
    '{"action": "level", "value": "标准"}',
    '{"action": "level", "value": 1}',
    '{"action": "level", "value": true}',
    '{"action": "level", "value": null}',
    '{"action": "level", "value": ["easy"]}',
    '{"action": "level", "value": "easy", "extra": 1}',
    '{"action": "level", "value": "easy", "type": "level"}',
    '{"action": "level", "index": 1, "value": "easy"}',
    '{"action": "level", "row": 0, "col": 0, "value": "easy"}',
    '{"value": "easy"}',
    '{"type": "level", "value": "master"}',
    '{"action": "set", "row": 0, "col": 0, "value": 1, "level": "easy"}',
    # duplicate keys and non-finite constants
    '{"action": "set", "row": 0, "col": 0, "value": 1, "value": 2}',
    '{"action": "undo", "action": "reset"}',
    '{"row": 0, "col": 0, "row": 1, "value": 2}',
    '{"action": "set", "row": 0, "col": 0, "value": NaN}',
    '{"action": "set", "row": 0, "col": 0, "value": Infinity}',
    '{"action": "set", "row": -Infinity, "col": 0, "value": 1}',
    '{"action": "set", "row": 1e2, "col": 0, "value": 1}',
    '{"action": "set", "row": 1e400, "col": 0, "value": 1}',
    # pathological nesting / oversized input
    '{"action": "set", "row": ' + "[" * 120 + "]" * 120 + ', "col": 0, "value": 1}',
    "[" * 1500 + "]" * 1500,
    '{"action": "set", "row": 0, "col": 0, "value": 1}' + " " * 500 + "x",
    '{"action": "set", "row": 0, "col": 0, "value": 1}' + " " * (MAX_PAYLOAD + 20),
    '{"a":' * 300 + "1" + "}" * 300,
    # non-string, non-dict objects
    None, True, False, 0, 40, 40.0, 3.5, [], [1, 2], (), (0, 0, 1), {}, set(), frozenset(),
    b'{"action": "set", "row": 0, "col": 0, "value": 1}', object(),
    {"row": 0, "col": 0, "value": True},
    {"action": "set", "row": 0, "col": 0, "value": 1, "extra": 1},
    {"action": "set", "type": "set", "row": 0, "col": 0, "value": 1},
    {"action": "set", "row": 0, "col": 0, "value": "1"},
    {"action": "erase", "row": 0},
    {"action": "undo", "value": 1},
    {"action": "level", "value": "nightmare"},
    {"action": "level", "value": True},
    {"action": "hint"},
    {"row": 1, "col": 2},
    {"row": 0, "col": 0, "value": 1, "op": "undo"},
    {1: "set", "row": 0, "col": 0, "value": 1},
)

# Plain integer payloads that parse but are out of range for the current size.
# (row, col, value) tuples are turned into set payloads by the test.
OUT_OF_RANGE_MOVES = (
    (-1, 0, 1), (0, -1, 1), (6, 0, 1), (0, 6, 1), (100, 100, 1),
    (0, 0, 0), (0, 0, 7), (0, 0, -1), (0, 0, 10 ** 30), (-(10 ** 30), 0, 1),
)


def _json(value):
    return json.dumps(value, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# 1. Bank / difficulty / independent uniqueness
# --------------------------------------------------------------------------- #


class TestDifficultyTable(unittest.TestCase):
    def test_three_tiers_and_documented_geometry(self):
        self.assertEqual(DIFFICULTY_ORDER, ("easy", "classic", "expert"))
        self.assertEqual(tuple(DIFFICULTIES), DIFFICULTY_ORDER)
        self.assertEqual(DEFAULT_DIFFICULTY, "classic")
        expected = {
            "easy": ("轻松", 4, 2, 2),
            "classic": ("经典", 6, 2, 3),
            "expert": ("挑战", 9, 3, 3),
        }
        for key, (name, size, box_rows, box_cols) in expected.items():
            spec = DIFFICULTIES[key]
            self.assertEqual((spec["name"], spec["size"], spec["box_rows"], spec["box_cols"]),
                             (name, size, box_rows, box_cols))
            self.assertEqual(spec["id"], key)
            self.assertEqual(size % box_rows, 0)
            self.assertEqual(size % box_cols, 0)
            self.assertTrue(1 <= box_rows <= size and 1 <= box_cols <= size)
            self.assertEqual(size * size // (box_rows * box_cols), size)  # size boxes
        self.assertEqual(difficulty_name(), "经典")
        self.assertEqual(difficulty_name("easy"), "轻松")
        self.assertEqual(resolve_difficulty("nonsense"), "classic")
        self.assertEqual(resolve_difficulty(None), "classic")

    def test_clue_ranges_and_bank_sizes(self):
        self.assertEqual(CLUE_RANGE, {"easy": (11, 12), "classic": (16, 16), "expert": (25, 25)})
        self.assertEqual({key: len(PUZZLE_BANK[key]) for key in DIFFICULTY_ORDER},
                         {"easy": 8, "classic": 10, "expert": 12})
        # "约 12–25" clues per tier: 4×4 uses 11–12 (only 16 cells, 4–5 blanks),
        # 6×6 uses 16 and 9×9 uses 25.  Every tier leaves at least four blanks.
        for key, entries in PUZZLE_BANK.items():
            spec = DIFFICULTIES[key]
            self.assertEqual(spec["clue_range"], CLUE_RANGE[key])
            for entry in entries:
                self.assertEqual(len(entry["puzzle"]), spec["size"] ** 2)
                self.assertEqual(len(entry["solution"]), spec["size"] ** 2)
                self.assertEqual(entry["difficulty"], key)
                self.assertEqual(entry["clues"], sum(1 for value in entry["puzzle"] if value))
                self.assertTrue(11 <= entry["clues"] <= 25, entry["id"])
                self.assertGreaterEqual(entry["clues"], 4)
                self.assertGreaterEqual(spec["size"] ** 2 - entry["clues"], 4)

    def test_entry_ids_are_unique_and_well_formed(self):
        all_ids = [entry["id"] for entries in PUZZLE_BANK.values() for entry in entries]
        self.assertEqual(len(all_ids), len(set(all_ids)))
        self.assertEqual(len(all_ids), 8 + 10 + 12)
        for key, entries in PUZZLE_BANK.items():
            for index, entry in enumerate(entries, 1):
                self.assertEqual(entry["id"], f"{key}-{index:02d}")
        puzzles = [tuple(entry["puzzle"]) for entries in PUZZLE_BANK.values() for entry in entries]
        self.assertEqual(len(puzzles), len(set(puzzles)), "every bank puzzle should be distinct")


class TestUniqueSolutions(unittest.TestCase):
    def test_every_bank_puzzle_is_valid_and_has_exactly_one_solution(self):
        checked = 0
        for key, entries in PUZZLE_BANK.items():
            spec = DIFFICULTIES[key]
            size, box_rows, box_cols = spec["size"], spec["box_rows"], spec["box_cols"]
            for entry in entries:
                puzzle = list(entry["puzzle"])
                stored = list(entry["solution"])
                with self.subTest(entry=entry["id"]):
                    # givens agree with the stored answer
                    self.assertTrue(all(value == 0 or value == stored[index]
                                        for index, value in enumerate(puzzle)))
                    # the stored answer is a complete, legal Sudoku grid
                    assert_complete_valid_grid(self, stored, size, box_rows, box_cols)
                    # the independent set-based solver finds exactly one answer...
                    solutions = independent_solutions(puzzle, size, box_rows, box_cols, limit=2)
                    self.assertEqual(len(solutions), 1, f"{entry['id']} is not uniquely solvable")
                    # ...and it is the stored answer
                    self.assertEqual(solutions[0], stored, f"{entry['id']}: answer mismatch")
                    # the row/column/box rules hold for every given (no initial clash)
                    for row in range(size):
                        values = [puzzle[row * size + col] for col in range(size) if puzzle[row * size + col]]
                        self.assertEqual(len(values), len(set(values)))
                    for col in range(size):
                        values = [puzzle[row * size + col] for row in range(size) if puzzle[row * size + col]]
                        self.assertEqual(len(values), len(set(values)))
                    checked += 1
        self.assertEqual(checked, 30)

    def test_backend_solver_agrees_with_the_reference_solver(self):
        self.assertTrue(validate_bank())
        for key, entries in PUZZLE_BANK.items():
            for entry in entries:
                with self.subTest(entry=entry["id"]):
                    self.assertEqual(count_solutions(entry["puzzle"], key, 2), 1)
                    self.assertEqual(count_solutions(list(entry["puzzle"]), key, limit=2), 1)
                    self.assertEqual(solve_puzzle(entry["puzzle"], key), list(entry["solution"]))
                    self.assertEqual(solve_puzzle(list(entry["puzzle"]), key), list(entry["solution"]))

    def test_solver_reports_zero_and_multiple_solutions(self):
        # 4×4 where rows 0 and 2 still can swap the 1/2 rectangle in columns
        # 0–1 → exactly 2 solutions.
        ambiguous = _decode("0034341200434321")
        self.assertEqual(len(independent_solutions(ambiguous, 4, 2, 2, limit=2)), 2)
        self.assertEqual(count_solutions(ambiguous, "easy", 2), 2)
        self.assertIsNotNone(solve_puzzle(ambiguous, "easy"))
        # An empty 4×4 grid has far more than two solutions; both solvers cap at 2.
        self.assertEqual(len(independent_solutions([0] * 16, 4, 2, 2, limit=2)), 2)
        self.assertEqual(count_solutions([0] * 16, "easy", 2), 2)
        self.assertEqual(count_solutions([0] * 16, "easy", 1), 1)
        # A row clash makes the puzzle unsolvable.
        broken = _decode("1100000000000000")
        self.assertEqual(independent_solutions(broken, 4, 2, 2, limit=2), [])
        self.assertEqual(count_solutions(broken, "easy", 2), 0)
        self.assertIsNone(solve_puzzle(broken, "easy"))
        # A wrong clue that introduces a row/column clash makes it unsolvable.
        almost = _decode("2314002332401402")
        almost[2] = 2  # row 0 becomes 2,3,2,4
        self.assertEqual(independent_solutions(almost, 4, 2, 2, limit=2), [])
        self.assertEqual(count_solutions(almost, "easy", 2), 0)

    def test_solver_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            count_solutions([0] * 15, "easy")
        with self.assertRaises(ValueError):
            count_solutions([0] * 16, "nightmare")
        with self.assertRaises(ValueError):
            count_solutions([5] + [0] * 15, "easy")
        # A silly limit is tolerated and falls back to 2.
        self.assertEqual(count_solutions([0] * 16, "easy", limit=0), 2)
        self.assertEqual(count_solutions([0] * 16, "easy", limit=-1), 2)
        self.assertEqual(count_solutions([0] * 16, "easy", limit="2"), 2)
        with self.assertRaises(ValueError):
            solve_puzzle([0] * 16, "nightmare")
        with self.assertRaises(ValueError):
            count_solutions(None, "easy")
        # solve_puzzle only rejects shape/type; an inconsistent grid is unsolvable.
        self.assertEqual(count_solutions([0] * 16, "easy", limit=1), 1)
        self.assertEqual(count_solutions([0] * 16, "easy", limit=7), 7)

    def test_solver_does_not_mutate_its_input(self):
        entry = PUZZLE_BANK["expert"][0]
        puzzle = list(entry["puzzle"])
        before = list(puzzle)
        count_solutions(puzzle, "expert", 2)
        solve_puzzle(puzzle, "expert")
        self.assertEqual(puzzle, before)
        text = "".join(str(value) for value in before)
        self.assertEqual(count_solutions(text, "expert", 2), 1)


# --------------------------------------------------------------------------- #
# 2. Game contract, opening view, public allowlist
# --------------------------------------------------------------------------- #


class TestContractAndView(unittest.TestCase):
    def test_game_contract(self):
        game = SudokuGame()
        self.assertIsInstance(game, Game)
        self.assertEqual(SudokuGame.name, "数独")
        self.assertEqual(SudokuGame.short_name, "数独")
        self.assertEqual(SudokuGame.category, PUZZLE_GAMES)
        self.assertEqual(SudokuGame.web_script, "games/sudoku.js")
        self.assertEqual(SudokuGame.duration, "3–12 分钟")
        self.assertIn("数独", SudokuGame.description)
        self.assertEqual(SudokuGame.icon, "⊡")
        self.assertEqual(len(SudokuGame.icon), 1)
        self.assertNotIn(SudokuGame.icon, {"⊞", "▦", "▣", "✹", "❖", "◉", "◐", "✦", "✎", "#", "÷"})
        self.assertTrue(REQUIRED_ALIASES.issubset(set(SudokuGame.aliases)))
        self.assertTrue(all(isinstance(alias, str) and alias.strip() for alias in SudokuGame.aliases))
        self.assertEqual(len(SudokuGame.aliases), len(set(SudokuGame.aliases)))
        # Aliases must not collide with the built-in games' names/aliases.
        for other in ("五子棋", "扫雷", "24 点", "数字华容道", "2048 方阵", "推箱子", "猜数字",
                      "黑白棋", "四子棋", "中国象棋", "记忆翻牌", "成语接龙", "看图猜成语",
                      "三钱起卦", "塔罗占卜", "一句话故事接龙", "角色扮演", "长篇故事"):
            self.assertNotIn(other, SudokuGame.aliases)
        self.assertEqual(SudokuGame.player_roles.get("human"), "用户玩家，负责在数独棋盘上填数、擦除、撤销和切换难度")
        self.assertIn("ai", SudokuGame.player_roles)

    def test_quick_messages(self):
        messages = SudokuGame.quick_messages
        self.assertGreaterEqual(len(messages), 3)
        labels = []
        for item in messages:
            self.assertEqual(len(item), 2)
            label, prompt = item
            self.assertIsInstance(label, str)
            self.assertIsInstance(prompt, str)
            self.assertTrue(label.strip())
            self.assertTrue(prompt.strip())
            labels.append(label)
        self.assertEqual(len(labels), len(set(labels)))

    def test_controls_use_shared_menu_and_do_not_duplicate_it(self):
        game, state = fresh_state()
        controls = game.controls(state)
        self.assertEqual(controls["type"], "custom")
        self.assertEqual(controls["again_label"], "再来一局")
        self.assertEqual(controls["concede_label"], "结束本局")
        # The hint button is the shared "更多 → 提示"; it must stay enabled.
        self.assertIsNot(controls.get("hint"), False)

    def test_start_returns_ready_classic_view(self):
        game, clock = make_game()
        rng = random.Random(20261222)
        data = game.start({}, rng)
        self.assertTrue(_state_is_json(data))
        view = game.public(data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertTrue(FORBIDDEN_PUBLIC_KEYS.isdisjoint(view))
        self.assertEqual((view["difficulty"], view["difficulty_name"]), ("classic", "经典"))
        self.assertEqual((view["rows"], view["cols"], view["size"]), (6, 6, 6))
        self.assertEqual((view["box_rows"], view["box_cols"]), (2, 3))
        self.assertEqual((view["total"], view["clues"], view["filled"], view["empty"]), (36, 16, 16, 20))
        self.assertEqual(view["puzzle"], view["board"])
        self.assertEqual(view["given"], [value != 0 for value in view["puzzle"]])
        self.assertEqual(view["status"], "ready")
        self.assertFalse(view["started"])
        self.assertFalse(view["difficulty_locked"])
        self.assertIsNone(view["started_at"])
        self.assertEqual(view["elapsed"], 0)
        self.assertFalse(view["finished"])
        self.assertFalse(view["completed"])
        self.assertEqual(view["outcome"], "")
        self.assertEqual((view["attempts"], view["mistakes"], view["wrong"]), (0, 0, []))
        self.assertIsNone(view["hint"])
        self.assertIsNone(view["best_time"])
        self.assertEqual(view["best_times"], {"easy": None, "classic": None, "expert": None})
        self.assertFalse(view["new_best"])
        self.assertFalse(view["undo_available"])
        self.assertIsNone(view["last_move"])
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.assertEqual([item["id"] for item in view["difficulties"]], list(DIFFICULTY_ORDER))
        for item in view["difficulties"]:
            self.assertEqual(set(item), DIFFICULTY_PUBLIC_KEYS)
            self.assertIsNone(item["best_time"])
            self.assertEqual(len(item["clues"]), 2)
        self.assertEqual(json.loads(json.dumps(view, ensure_ascii=False, allow_nan=False)), view)
        self.assertEqual(json.loads(json.dumps(data, ensure_ascii=False, allow_nan=False)), data)

    def test_start_defaults_to_classic_and_public_does_not_mutate_state(self):
        game, clock = make_game()
        data = game.start({}, random.Random(7))
        before = copy.deepcopy(data)
        view = game.public(data)
        view["board"][0] = 999
        view["difficulty"] = "expert"
        view["given"][0] = False
        view["hint"] = {"row": 0, "col": 0, "value": 1, "text": "x"}
        self.assertEqual(data, before)
        # A second public() call gives a fresh view again.
        self.assertEqual(game.public(data)["difficulty"], "classic")
        self.assertNotIn("solution", game.public(data))

    def test_no_solution_leaks_in_public_view_throughout_a_round(self):
        for difficulty in DIFFICULTY_ORDER:
            with self.subTest(difficulty=difficulty):
                game, clock = make_game()
                data = game._state_from_entry(PUZZLE_BANK[difficulty][0], None)
                rng = random.Random(3)
                for stage in ("ready", "playing", "hinted", "finished"):
                    if stage == "playing":
                        row, col = first_empty(data)
                        clock.advance(1.2)
                        game.advance(data, {"action": "set", "row": row, "col": col,
                                            "value": data["solution"][row * data["size"] + col]}, rng)
                    elif stage == "hinted":
                        game.hint(data)
                    elif stage == "finished":
                        fill_correct(game, clock, data)
                    view = game.public(data)
                    self.assertTrue(FORBIDDEN_PUBLIC_KEYS.isdisjoint(view))
                    self.assertEqual(set(view), PUBLIC_KEYS)
                    self.assertNotIn("solution", view)
                    for key, value in view.items():
                        self.assertNotIn("solution", str(key).lower())
                    # The raw view never carries the answer array; puzzle is only the givens.
                    serialized = json.dumps(view, ensure_ascii=False, allow_nan=False)
                    self.assertNotIn('"solution"', serialized)
                    self.assertNotIn('"history"', serialized)
                    self.assertNotIn('"puzzle_id"', serialized)
                    self.assertNotIn('"hint_count"', serialized)
                    self.assertNotIn('"event_seq"', serialized)
                    self.assertNotIn('"paused_at"', serialized)
                    self.assertEqual(view["puzzle"], data["puzzle"])
                    if stage in ("ready", "playing"):
                        self.assertIsNone(view["hint"])
                    if stage == "hinted":
                        hint = view["hint"]
                        self.assertEqual(set(hint), {"row", "col", "value", "text"})
                        self.assertEqual(hint["value"], data["solution"][hint["row"] * data["size"] + hint["col"]])
                        self.assertEqual(view["board"][hint["row"] * data["size"] + hint["col"]], 0)
                    if stage == "finished":
                        self.assertIsNone(view["hint"])
                        self.assertEqual(view["board"], data["solution"])
                    # `wrong` is a list of cell indices, never values.
                    self.assertTrue(all(type(index) is int for index in view["wrong"]))
                    self.assertEqual(set(data["solution"]) - {0}, set(range(1, data["size"] + 1)))

    def test_public_view_after_each_difficulty_level(self):
        game, clock = make_game()
        data = game.start({}, RecordingRng())
        for difficulty in DIFFICULTY_ORDER:
            if data["difficulty"] != difficulty:
                game.advance(data, {"action": "level", "value": difficulty}, RecordingRng())
            view = game.public(data)
            spec = DIFFICULTIES[difficulty]
            self.assertEqual(view["difficulty"], difficulty)
            self.assertEqual(view["difficulty_name"], spec["name"])
            self.assertEqual((view["size"], view["box_rows"], view["box_cols"]),
                             (spec["size"], spec["box_rows"], spec["box_cols"]))
            self.assertEqual(view["total"], spec["size"] ** 2)
            self.assertEqual(view["clues"], sum(1 for value in data["puzzle"] if value))
            self.assertEqual(view["filled"], view["clues"])
            self.assertEqual(view["empty"], view["total"] - view["clues"])
            self.assertEqual(view["status"], "ready")
            self.assertEqual(view["elapsed"], 0)
            for item in view["difficulties"]:
                self.assertEqual(item["size"], DIFFICULTIES[item["id"]]["size"])

    def test_public_falls_back_safely_on_corrupted_state(self):
        game, clock = make_game()
        corrupted = [
            None, {}, [], "classic", 7,
            {"difficulty": "classic"},
            {"difficulty": "nightmare", "size": 999},
            {"difficulty": "classic", "puzzle": [], "solution": [], "board": [], "given": []},
        ]
        base = game.start({}, random.Random(1))
        broken = copy.deepcopy(base)
        broken["solution"][0] = 0
        corrupted.append(broken)
        broken = copy.deepcopy(base)
        broken["given"][0] = "yes"
        corrupted.append(broken)
        broken = copy.deepcopy(base)
        broken["status"] = "won"
        corrupted.append(broken)
        broken = copy.deepcopy(base)
        broken["size"] = 9
        corrupted.append(broken)
        for bad in corrupted:
            with self.subTest(kind=type(bad).__name__):
                view = game.public(bad)
                self.assertEqual(set(view), PUBLIC_KEYS)
                self.assertTrue(FORBIDDEN_PUBLIC_KEYS.isdisjoint(view))
                self.assertIn(view["status"], STATUSES)
                self.assertEqual(len(view["board"]), view["total"])
                self.assertIsNone(view["hint"])
                json.dumps(view, ensure_ascii=False, allow_nan=False)
                self.assertIsInstance(game.advance(bad, '{"action": "undo"}', random.Random(1)), Turn)
                self.assertIsInstance(game.hint(bad), Turn)
                self.assertIsInstance(game.concede(bad), Turn)
                self.assertIsInstance(game.opening(bad), Turn)
                self.assertIsInstance(game.scene_details(view), dict)

    def test_corrupted_state_variants_are_rejected_without_crashing(self):
        game, clock = make_game()
        base = game.start({}, random.Random(1))
        mutations = [
            ("difficulty", None), ("difficulty", "nightmare"), ("difficulty", 1),
            ("size", 9), ("box_rows", 3), ("box_cols", 2),
            ("solution", []), ("solution", [0] * 36), ("puzzle", [0] * 35),
            ("board", "x" * 36), ("given", [1] * 36), ("given", [True] * 35),
            ("status", "won"), ("status", None),
            ("attempts", -1), ("attempts", True), ("attempts", "1"),
            ("mistakes", 1.5), ("event_seq", None), ("hint_count", -2),
            ("history", "none"), ("best_times", None), ("best_times", []),
            ("started_at", "now"), ("paused_at", float("nan")), ("ended_at", float("inf")),
            ("given", [not item for item in base["given"]]),
        ]
        for key, value in mutations:
            with self.subTest(key=key, value=repr(value)[:30]):
                data = copy.deepcopy(base)
                data[key] = value
                before = copy.deepcopy(data)
                rng = ExplodingRng()
                for payload in ('{"action": "undo"}', '{"action": "reset"}', '{"action": "level", "value": "easy"}',
                                '{"action": "set", "row": 0, "col": 0, "value": 1}'):
                    turn = game.advance(data, payload, rng)
                    self.assertIsInstance(turn, Turn)
                    self.assertFalse(turn.finished)
                self.assertEqual(data, before)
                self.assertIsInstance(game.public(data), dict)


def _state_is_json(data):
    try:
        return json.loads(json.dumps(data, ensure_ascii=False, allow_nan=False)) == data
    except (TypeError, ValueError):
        return False


# --------------------------------------------------------------------------- #
# 3. set / erase / undo / reset / level rules
# --------------------------------------------------------------------------- #


class TestSetPolicy(unittest.TestCase):
    def test_first_correct_set_starts_clock_and_counts_attempt(self):
        game, clock = make_game(1000.0)
        _, data = fresh_state(clock=clock)
        rng = ExplodingRng()  # no rng needed by set
        row, col = first_empty(data)
        value = data["solution"][row * data["size"] + col]
        turn = game.advance(data, {"action": "set", "row": row, "col": col, "value": value}, rng)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn("填入", turn.facts)
        index = row * data["size"] + col
        self.assertEqual(data["board"][index], value)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["started_at"], 1000.0)
        self.assertIsNone(data["ended_at"])
        self.assertEqual(data["attempts"], 1)
        self.assertEqual(data["mistakes"], 0)
        view = game.public(data)
        self.assertEqual(view["filled"], view["clues"] + 1)
        self.assertEqual(view["wrong"], [])
        self.assertEqual(view["difficulty_locked"], True)
        self.assertTrue(view["undo_available"])
        self.assertEqual(view["last_move"], {"kind": "set", "row": row, "col": col, "value": value})
        self.assertEqual(view["last_event"], {"seq": 1, "type": "set", "row": row, "col": col,
                                              "value": value, "correct": True})
        self.assertEqual((view["started"], view["started_at"], view["elapsed"]), (True, 1000.0, 0))
        # elapsed is floored whole seconds
        clock.advance(0.9)
        self.assertEqual(game.public(data)["elapsed"], 0)
        clock.advance(0.2)
        self.assertEqual(game.public(data)["elapsed"], 1)
        clock.advance(6.0)
        self.assertEqual(game.public(data)["elapsed"], 7)
        # JSON-round-trippable in flight
        self.assertTrue(_state_is_json(data))
        json.dumps(game.public(data), ensure_ascii=False, allow_nan=False)

    def test_setting_the_same_value_again_is_an_idempotent_noop(self):
        game, clock = make_game(2000.0)
        _, data = fresh_state(clock=clock)
        row, col = first_empty(data)
        value = data["solution"][row * data["size"] + col]
        payload = {"action": "set", "row": row, "col": col, "value": value}
        game.advance(data, payload, None)
        clock.advance(4.3)
        before = copy.deepcopy(data)
        turn = game.advance(data, payload, None)
        self.assertFalse(turn.finished)
        self.assertIn("已经是", turn.facts)
        self.assertEqual(data, before)
        self.assertEqual(data["attempts"], 1)
        self.assertEqual(data["event_seq"], 1)
        self.assertEqual(game.public(data)["elapsed"], 4)

    def test_given_cells_are_immutable(self):
        game, clock = make_game()
        _, data = fresh_state(clock=clock)
        size = data["size"]
        given_index = next(index for index, flag in enumerate(data["given"]) if flag)
        row, col = divmod(given_index, size)
        other = 1 if data["board"][given_index] != 1 else 2
        before = copy.deepcopy(data)
        for payload in (
            {"action": "set", "row": row, "col": col, "value": other},
            {"action": "erase", "row": row, "col": col},
            {"action": "set", "row": row, "col": col, "value": data["board"][given_index]},
        ):
            turn = game.advance(data, payload, None)
            self.assertIsInstance(turn, Turn)
            self.assertFalse(turn.finished)
            self.assertIn("给定", turn.facts)
            self.assertEqual(data, before)
        self.assertEqual(data["attempts"], 0)
        self.assertIsNone(data["started_at"])
        self.assertEqual(data["status"], "ready")

    def test_value_that_conflicts_with_row_column_or_box_is_rejected(self):
        game, clock = make_game(3000.0)
        _, data = fresh_state(clock=clock)
        row, col, value = find_conflicting_move(data)
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "set", "row": row, "col": col, "value": value}, None)
        self.assertFalse(turn.finished)
        self.assertIn("冲突", turn.facts)
        self.assertIn("没有生效", turn.facts)
        self.assertTrue(turn.generated)
        self.assertEqual(data, before)
        self.assertEqual(data["attempts"], 0)
        self.assertEqual(data["mistakes"], 0)
        self.assertIsNone(data["started_at"])
        self.assertIsNone(data["last_move"])
        self.assertEqual(data["last_event"], {"seq": 0, "type": "start"})
        self.assertEqual(data["history"], [])
        self.assertEqual(game.public(data)["elapsed"], 0)

    def test_conflict_with_a_player_number_is_rejected_too(self):
        game, clock = make_game(4000.0)
        _, data = fresh_state(clock=clock)
        size = data["size"]
        row, col = first_empty(data)
        index = row * size + col
        value = data["solution"][index]
        game.advance(data, {"action": "set", "row": row, "col": col, "value": value}, None)
        # Another empty cell in the same row/column/box now clashes with that value.
        peers = [other for other in _peer_indices(data, index) if data["board"][other] == 0]
        self.assertTrue(peers, "test fixture needs a second empty peer")
        target = peers[0]
        target_row, target_col = divmod(target, size)
        clock.advance(2.0)
        moved_before = copy.deepcopy(data)
        before_view = game.public(data)
        turn = game.advance(data, {"action": "set", "row": target_row, "col": target_col, "value": value}, None)
        self.assertIn("冲突", turn.facts)
        self.assertEqual(data, moved_before)
        self.assertEqual(data["attempts"], 1)
        self.assertEqual(data["mistakes"], 0)
        after_view = game.public(data)
        self.assertEqual(after_view["last_event"], before_view["last_event"])
        self.assertEqual(after_view["last_move"], before_view["last_move"])
        self.assertEqual(after_view["undo_available"], True)

    def test_nonconflicting_wrong_value_is_accepted_flagged_and_counted(self):
        game, clock = make_game(5000.0)
        _, data = fresh_state(clock=clock)
        size = data["size"]
        row, col, wrong = find_nonconflicting_wrong(data)
        index = row * size + col
        correct = data["solution"][index]
        turn = game.advance(data, {"action": "set", "row": row, "col": col, "value": wrong}, None)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn("不对", turn.facts)
        self.assertIn("失误", turn.facts)
        self.assertIn("擦除", turn.facts)
        self.assertNotIn("正确", turn.facts)
        self.assertNotIn("应该", turn.facts)
        self.assertNotIn("答案是", turn.facts)
        self.assertNotIn(f"应填 {correct}", turn.facts)
        self.assertEqual(data["board"][index], wrong)
        self.assertEqual(data["attempts"], 1)
        self.assertEqual(data["mistakes"], 1)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["started_at"], 5000.0)  # a wrong but legal first move starts the clock
        view = game.public(data)
        self.assertEqual(view["wrong"], [index])
        self.assertEqual(view["filled"], view["clues"] + 1)
        self.assertFalse(view["finished"])
        self.assertEqual(view["last_event"]["type"], "set")
        self.assertIs(view["last_event"]["correct"], False)
        self.assertEqual(view["last_event"]["value"], wrong)
        self.assertEqual(view["last_move"], {"kind": "set", "row": row, "col": col, "value": wrong})
        self.assertTrue(view["undo_available"])
        self.assertNotIn("solution", view)
        # It is not a win even if it were the last empty cell filled *correctly* elsewhere:
        self.assertNotEqual(view["board"], data["solution"])

    def test_wrong_entry_can_be_overwritten_with_the_correct_value(self):
        game, clock = make_game(5100.0)
        _, data = fresh_state(clock=clock)
        size = data["size"]
        row, col, wrong = find_nonconflicting_wrong(data)
        index = row * size + col
        correct = data["solution"][index]
        game.advance(data, {"action": "set", "row": row, "col": col, "value": wrong}, None)
        clock.advance(2.5)
        turn = game.advance(data, {"action": "set", "row": row, "col": col, "value": correct}, None)
        self.assertFalse(turn.finished)
        self.assertIn("填入", turn.facts)
        view = game.public(data)
        self.assertEqual(view["board"][index], correct)
        self.assertEqual(view["wrong"], [])
        self.assertEqual(view["attempts"], 2)
        self.assertEqual(view["mistakes"], 1)  # mistakes are historical attempts
        self.assertEqual(view["last_event"]["correct"], True)
        self.assertEqual(view["elapsed"], 2)
        self.assertEqual(len(data["history"]), 2)
        # One undo restores the wrong value, a second undo clears the cell.
        game.advance(data, {"action": "undo"}, None)
        self.assertEqual(data["board"][index], wrong)
        self.assertEqual(game.public(data)["wrong"], [index])
        game.advance(data, {"action": "undo"}, None)
        self.assertEqual(data["board"][index], 0)
        self.assertEqual(data["attempts"], 2)
        self.assertEqual(data["mistakes"], 1)

    def test_overwriting_a_correct_value_with_another_legal_value_is_allowed(self):
        game, clock = make_game(5200.0)
        _, data = fresh_state(clock=clock)
        size = data["size"]
        row, col = first_empty(data)
        index = row * size + col
        correct = data["solution"][index]
        game.advance(data, {"action": "set", "row": row, "col": col, "value": correct}, None)
        # Pick any other legal (non-clashing) value: it is necessarily wrong.
        peer_values = {data["board"][other] for other in _peer_indices(data, index) if data["board"][other]}
        replacement = next(value for value in range(1, size + 1)
                           if value != correct and value not in peer_values)
        clock.advance(1.0)
        game.advance(data, {"action": "set", "row": row, "col": col, "value": replacement}, None)
        view = game.public(data)
        self.assertEqual(view["board"][index], replacement)
        self.assertEqual(view["wrong"], [index])
        self.assertEqual(view["attempts"], 2)
        self.assertEqual(view["mistakes"], 1)
        self.assertEqual(data["history"][-1], {"row": row, "col": col, "before": correct, "after": replacement})
        game.advance(data, {"action": "undo"}, None)
        self.assertEqual(data["board"][index], correct)
        self.assertEqual(game.public(data)["wrong"], [])

    def test_erase_clears_player_entries_only(self):
        game, clock = make_game(6000.0)
        _, data = fresh_state(clock=clock)
        size = data["size"]
        # Empty cell: erasing is a no-op.
        row, col = first_empty(data)
        index = row * size + col
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "erase", "row": row, "col": col}, None)
        self.assertIn("本来就是空格", turn.facts)
        self.assertEqual(data, before)
        # Given cell: erase is refused.
        given_index = next(i for i, flag in enumerate(data["given"]) if flag)
        grow, gcol = divmod(given_index, size)
        turn = game.advance(data, {"action": "erase", "row": grow, "col": gcol}, None)
        self.assertIn("给定", turn.facts)
        self.assertEqual(data, before)
        # Fill then erase.
        wrong = find_nonconflicting_wrong(data)
        value = wrong[2]
        row, col = wrong[0], wrong[1]
        index = row * size + col
        game.advance(data, {"action": "set", "row": row, "col": col, "value": value}, None)
        clock.advance(3.2)
        self.assertEqual(game.public(data)["wrong"], [index])
        # A hint is cleared by a state-changing erase.
        game.hint(data)
        self.assertIsNotNone(data["hint"])
        turn = game.advance(data, {"action": "erase", "row": row, "col": col}, None)
        self.assertFalse(turn.finished)
        self.assertIn("擦除", turn.facts)
        view = game.public(data)
        self.assertEqual(data["board"][index], 0)
        self.assertEqual(view["wrong"], [])
        self.assertIsNone(view["hint"])
        self.assertEqual(view["attempts"], 1)
        self.assertEqual(view["mistakes"], 1)  # erase does not undo the recorded attempt
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["elapsed"], 3)
        self.assertEqual(view["last_event"], {"seq": view["last_event"]["seq"], "type": "erase",
                                              "row": row, "col": col, "value": 0})
        self.assertEqual(view["last_move"], {"kind": "erase", "row": row, "col": col, "value": 0})
        self.assertTrue(view["undo_available"])
        # Undo restores the erased value.
        game.advance(data, {"action": "undo"}, None)
        self.assertEqual(data["board"][index], value)
        self.assertEqual(game.public(data)["wrong"], [index])
        self.assertEqual(game.public(data)["last_move"], {"kind": "undo", "row": row, "col": col, "value": value})

    def test_out_of_range_integers_are_rejected_without_side_effects(self):
        game, clock = make_game(7000.0)
        _, data = fresh_state(clock=clock)
        before = copy.deepcopy(data)
        for row, col, value in OUT_OF_RANGE_MOVES:
            with self.subTest(row=row, col=col, value=value):
                turn = game.advance(data, {"action": "set", "row": row, "col": col, "value": value}, None)
                self.assertIsInstance(turn, Turn)
                self.assertFalse(turn.finished)
                self.assertTrue(turn.generated)
                self.assertTrue(turn.facts)
                self.assertEqual(data, before)
                turn = game.advance(data, {"action": "erase", "row": row, "col": col}, None)
                self.assertIsInstance(turn, Turn)
                self.assertEqual(data, before)
        self.assertIsNone(data["started_at"])
        self.assertEqual(data["attempts"], 0)
        self.assertEqual(data["history"], [])

    def test_bad_payloads_are_ignored_on_ready_and_playing_boards(self):
        game, clock = make_game(8000.0)
        _, ready = fresh_state(clock=clock)
        game2, clock2 = make_game(8000.0)
        _, playing = fresh_state(clock=clock2)
        row, col = first_empty(playing)
        game2.advance(playing, {"action": "set", "row": row, "col": col,
                                "value": playing["solution"][row * playing["size"] + col]}, None)
        game2.hint(playing)
        clock2.advance(2.0)
        rng = RecordingRng()
        for label, state, active_game in (("ready", ready, game), ("playing", playing, game2)):
            before = copy.deepcopy(state)
            for payload in BAD_PAYLOADS:
                with self.subTest(board=label, payload=repr(payload)[:60]):
                    turn = active_game.advance(state, payload, rng)
                    self.assertIsInstance(turn, Turn, "advance must never raise or return non-Turn")
                    self.assertFalse(turn.finished)
                    self.assertTrue(turn.generated)
                    self.assertEqual(state, before)
            self.assertEqual(rng.calls, [], "invalid payloads must not consume rng")
        # The hint set before the bad payloads is untouched, and the clock still runs.
        self.assertIsNotNone(playing["hint"])
        self.assertEqual(playing["attempts"], 1)
        self.assertEqual(playing["mistakes"], 0)
        self.assertEqual(playing["status"], "playing")
        clock2.advance(1.0)
        self.assertEqual(game2.public(playing)["elapsed"], 3)

    def test_action_aliases_and_top_level_set_are_accepted(self):
        game, clock = make_game(9000.0)
        _, data = fresh_state(clock=clock)
        size = data["size"]
        empties = [index for index, value in enumerate(data["board"]) if value == 0]
        sequence = []
        first = empties[0]
        r, c = divmod(first, size)
        # Plain top-level set shape without "action".
        turn = game.advance(data, {"row": r, "col": c, "value": data["solution"][first]}, None)
        self.assertIn("填入", turn.facts)
        self.assertEqual(data["board"][first], data["solution"][first])
        # `type` and `op` aliases for set / erase / undo / reset.
        second = empties[1]
        r2, c2 = divmod(second, size)
        turn = game.advance(data, {"type": "set", "row": r2, "col": c2, "value": data["solution"][second]}, None)
        self.assertIn("填入", turn.facts)
        turn = game.advance(data, {"op": "erase", "row": r2, "col": c2}, None)
        self.assertIn("擦除", turn.facts)
        self.assertEqual(data["board"][second], 0)
        turn = game.advance(data, {"type": "undo"}, None)
        self.assertIn("撤销", turn.facts)
        self.assertEqual(data["board"][second], data["solution"][second])
        turn = game.advance(data, {"op": "undo"}, None)
        self.assertIn("撤销", turn.facts)
        self.assertEqual(data["board"][second], 0)
        turn = game.advance(data, {"type": "reset"}, None)
        self.assertIn("重置", turn.facts)
        self.assertEqual(data["status"], "ready")
        # JSON string with surrounding whitespace is still valid.
        turn = game.advance(data, "  " + _json({"action": "level", "value": "easy"}) + "  ", RecordingRng())
        self.assertIn("已切换到", turn.facts)
        self.assertEqual(data["difficulty"], "easy")
        # Valid but unusual: no extra fields, ints only.
        self.assertEqual(parse_payload('{"row": 0, "col": 1, "value": 2}'), ("set", 0, 1, 2))
        self.assertEqual(parse_payload('{"action": "set", "row": 0, "col": 1, "value": 2}'), ("set", 0, 1, 2))
        self.assertEqual(parse_payload('{"type": "erase", "row": 3, "col": 2}'), ("erase", 3, 2))
        self.assertEqual(parse_payload('{"op": "undo"}'), ("undo",))
        self.assertEqual(parse_payload('{"action": "reset"}'), ("reset",))
        self.assertEqual(parse_payload('{"action": "level", "value": "expert"}'), ("level", "expert"))
        self.assertIsNone(parse_payload(None))
        self.assertIsNone(parse_payload(""))
        _ = sequence


class TestUndoResetAndLevel(unittest.TestCase):
    def test_undo_walks_history_and_stops_at_the_beginning(self):
        game, clock = make_game(11000.0)
        _, data = fresh_state(clock=clock)
        size = data["size"]
        empties = [index for index, value in enumerate(data["board"]) if value == 0]
        first, second = empties[0], empties[1]
        r1, c1 = divmod(first, size)
        r2, c2 = divmod(second, size)
        v1 = data["solution"][first]
        game.advance(data, {"action": "set", "row": r1, "col": c1, "value": v1}, None)
        clock.advance(1.0)
        # second is filled with a wrong value if legal (against the *current*
        # board, which now contains v1), else with its correct one.
        peer_values = {data["board"][other] for other in _peer_indices(data, second) if data["board"][other]}
        v2 = next((value for value in range(1, size + 1)
                   if value != data["solution"][second] and value not in peer_values), data["solution"][second])
        game.advance(data, {"action": "set", "row": r2, "col": c2, "value": v2}, None)
        clock.advance(1.0)
        before_undo = copy.deepcopy(data)
        self.assertTrue(game.public(data)["undo_available"])
        game.advance(data, {"action": "undo"}, None)
        self.assertEqual(data["board"][second], 0)
        self.assertEqual(data["board"][first], v1)
        self.assertIsNone(data["hint"])
        self.assertEqual(data["last_event"]["type"], "undo")
        self.assertEqual(data["last_event"]["row"], r2)
        self.assertEqual(data["last_event"]["value"], 0)
        self.assertEqual(data["last_move"], {"kind": "undo", "row": r2, "col": c2, "value": 0})
        self.assertEqual(data["attempts"], before_undo["attempts"])
        self.assertEqual(data["mistakes"], before_undo["mistakes"])
        game.advance(data, {"action": "undo"}, None)
        self.assertEqual(data["board"][first], 0)
        self.assertEqual(game.public(data)["undo_available"], False)
        self.assertEqual(data["board"], data["puzzle"])
        # Nothing left: undo is an explanatory no-op.
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "undo"}, None)
        self.assertIn("没有可以撤销", turn.facts)
        self.assertEqual(data, before)
        # Timer kept running across undos and status stays playing.
        self.assertEqual(data["status"], "playing")
        self.assertEqual(game.public(data)["elapsed"], 2)

    def test_undo_history_is_bounded_to_100_and_does_not_decrement_counters(self):
        game, clock = make_game(12000.0)
        _, data = fresh_state(clock=clock)
        size = data["size"]
        index = next(i for i, value in enumerate(data["board"]) if value == 0)
        row, col = divmod(index, size)
        value = data["solution"][index]
        # 105 alternating set/erase actions; only the last 100 remain undoable.
        for step in range(105):
            if step % 2 == 0:
                game.advance(data, {"action": "set", "row": row, "col": col, "value": value}, None)
            else:
                game.advance(data, {"action": "erase", "row": row, "col": col}, None)
            clock.advance(0.01)
        self.assertEqual(len(data["history"]), MAX_HISTORY)
        self.assertEqual(data["attempts"], 53)
        self.assertEqual(data["mistakes"], 0)
        self.assertEqual(data["board"][index], value)  # action 105 (odd count) is set
        undone = 0
        while game.public(data)["undo_available"]:
            game.advance(data, {"action": "undo"}, None)
            undone += 1
        self.assertEqual(undone, MAX_HISTORY)
        # Actions 1-5 are no longer undoable; after undoing 100 steps the board
        # equals the state right after action 5 (a set of the same value).
        self.assertEqual(data["board"][index], value)
        self.assertEqual(data["history"], [])
        self.assertEqual(data["attempts"], 53)
        self.assertFalse(game.public(data)["undo_available"])
        before = copy.deepcopy(data)
        game.advance(data, {"action": "undo"}, None)
        self.assertEqual(data, before)

    def test_reset_returns_the_same_puzzle_to_ready_and_keeps_best_times(self):
        best = {"easy": 9, "classic": 27, "expert": 120}
        game, clock = make_game(13000.0)
        _, data = fresh_state("classic", best_times=best, clock=clock)
        puzzle = list(data["puzzle"])
        size = data["size"]
        row, col, wrong = find_nonconflicting_wrong(data)
        game.advance(data, {"action": "set", "row": row, "col": col, "value": wrong}, None)
        clock.advance(5.6)
        game.advance(data, {"action": "set", "row": row, "col": col,
                            "value": data["solution"][row * size + col]}, None)
        game.hint(data)
        self.assertEqual(data["status"], "playing")
        seq_before = data["event_seq"]
        turn = game.advance(data, {"action": "reset"}, None)
        self.assertFalse(turn.finished)
        self.assertIn("重置", turn.facts)
        view = game.public(data)
        self.assertEqual(data["board"], puzzle)
        self.assertEqual(view["puzzle"], puzzle)
        self.assertEqual(data["status"], "ready")
        self.assertEqual(view["status"], "ready")
        self.assertEqual(view["elapsed"], 0)
        self.assertIsNone(data["started_at"])
        self.assertIsNone(data["ended_at"])
        self.assertIsNone(data["paused_at"])
        self.assertEqual(view["attempts"], 0)
        self.assertEqual(view["mistakes"], 0)
        self.assertEqual(view["wrong"], [])
        self.assertIsNone(view["hint"])
        self.assertFalse(view["undo_available"])
        self.assertFalse(view["difficulty_locked"])
        self.assertFalse(view["new_best"])
        self.assertEqual(view["best_times"], best)
        self.assertEqual(view["best_time"], 27)
        self.assertEqual([item["best_time"] for item in view["difficulties"]], [9, 27, 120])
        self.assertEqual(data["history"], [])
        self.assertEqual(data["hint_count"], 0)
        self.assertEqual(data["event_seq"], seq_before + 1)
        self.assertEqual(view["last_event"], {"seq": seq_before + 1, "type": "reset"})
        self.assertIsNone(view["last_move"])
        self.assertIsNone(view["last_event"].get("value"))
        # After reset the tier is unlocked again, and a new first move starts a
        # fresh clock at the current time.
        clock.advance(9.0)
        turn = game.advance(data, {"action": "level", "value": "easy"}, RecordingRng())
        self.assertIn("已切换到", turn.facts)
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(game.public(data)["best_times"], best)
        self.assertEqual(game.public(data)["best_time"], 9)
        row, col = first_empty(data)
        game.advance(data, {"action": "set", "row": row, "col": col,
                            "value": data["solution"][row * data["size"] + col]}, None)
        view = game.public(data)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["started_at"], clock.t)
        self.assertEqual(view["elapsed"], 0)
        self.assertEqual(view["attempts"], 1)

    def test_reset_after_level_switch_keeps_the_current_levels_best_times(self):
        best = {"easy": 4, "classic": None, "expert": 300}
        game, clock = make_game()
        _, data = fresh_state("classic", best_times=best, clock=clock)
        game.advance(data, {"action": "level", "value": "expert"}, RecordingRng())
        self.assertEqual(data["difficulty"], "expert")
        self.assertEqual(len(data["puzzle"]), 81)
        puzzle = list(data["puzzle"])
        # make one wrong move on the expert board, then reset
        row, col, wrong = find_nonconflicting_wrong(data)
        game.advance(data, {"action": "set", "row": row, "col": col, "value": wrong}, None)
        game.advance(data, {"action": "reset"}, None)
        view = game.public(data)
        self.assertEqual(data["difficulty"], "expert")
        self.assertEqual(data["puzzle"], puzzle)
        self.assertEqual(data["board"], puzzle)
        self.assertEqual(view["status"], "ready")
        self.assertEqual(view["best_times"], best)
        self.assertEqual(view["best_time"], 300)

    def test_reset_is_refused_after_the_round_ended(self):
        game, clock = make_game(14000.0)
        _, data = fresh_state("easy", clock=clock)
        turn = fill_correct(game, clock, data)
        self.assertTrue(turn.finished)
        won = copy.deepcopy(data)
        turn = game.advance(data, {"action": "reset"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data, won)
        # Same after concede.
        game2, clock2 = make_game(15000.0)
        _, data2 = fresh_state("easy", clock=clock2)
        game2.concede(data2)
        stopped = copy.deepcopy(data2)
        turn = game2.advance(data2, {"action": "reset"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data2, stopped)

    def test_level_switch_only_before_first_accepted_set(self):
        best = {"easy": 5, "classic": 19, "expert": 90}
        game, clock = make_game(16000.0)
        _, data = fresh_state("classic", best_times=best, clock=clock)
        classic_puzzle = list(data["puzzle"])
        classic_id = data["puzzle_id"]
        # A hint in the ready state does not lock the tier and is cleared by level.
        game.hint(data)
        self.assertEqual(data["status"], "ready")
        self.assertIsNotNone(data["hint"])
        turn = game.advance(data, {"action": "level", "value": "easy"}, RecordingRng(pick="last"))
        self.assertFalse(turn.finished)
        self.assertIn("已切换到", turn.facts)
        self.assertIn("轻松", turn.facts)
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual((data["size"], data["box_rows"], data["box_cols"]), (4, 2, 2))
        self.assertIsNone(data["started_at"])
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["elapsed"] if "elapsed" in data else 0, 0)
        self.assertEqual(data["attempts"], 0)
        self.assertEqual(data["history"], [])
        self.assertIsNone(data["hint"])
        self.assertIsNone(data["last_move"])
        self.assertEqual(data["best_times"], best)
        self.assertEqual(data["event_seq"], 2)
        self.assertEqual(data["last_event"], {"seq": 2, "type": "level", "difficulty": "easy"})
        self.assertEqual(len(data["puzzle"]), 16)
        easy_ids = {entry["id"] for entry in PUZZLE_BANK["easy"]}
        self.assertIn(data["puzzle_id"], easy_ids)
        self.assertNotEqual(data["puzzle_id"], classic_id)
        view = game.public(data)
        self.assertEqual(view["best_times"], best)
        self.assertEqual(view["best_time"], 5)
        self.assertFalse(view["difficulty_locked"])
        self.assertIsNone(view["hint"])
        # Switching to the same tier is a no-op.
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "level", "value": "easy"}, RecordingRng())
        self.assertIn("已经是", turn.facts)
        self.assertEqual(data, before)
        # Switching again goes through and gives a different puzzle of the tier.
        game.advance(data, {"action": "level", "value": "expert"}, RecordingRng(pick="first"))
        self.assertEqual(data["difficulty"], "expert")
        self.assertEqual(len(data["puzzle"]), 81)
        self.assertEqual(data["best_times"], best)
        self.assertEqual(data["event_seq"], 3)
        self.assertEqual(data["last_event"], {"seq": 3, "type": "level", "difficulty": "expert"})
        expert_ids = {entry["id"] for entry in PUZZLE_BANK["expert"]}
        self.assertIn(data["puzzle_id"], expert_ids)
        # Back to classic picks a *different* classic puzzle than the first one.
        game.advance(data, {"action": "level", "value": "classic"}, RecordingRng(pick="last"))
        self.assertEqual(data["difficulty"], "classic")
        self.assertNotEqual(data["puzzle_id"], classic_id)
        self.assertEqual(len(data["puzzle"]), 36)
        self.assertEqual(game.public(data)["best_times"], best)
        self.assertEqual(data["started_at"], None)
        clock.advance(50.0)
        self.assertEqual(game.public(data)["elapsed"], 0)

    def test_level_is_locked_after_first_correct_or_wrong_set(self):
        for kind in ("correct", "wrong"):
            with self.subTest(kind=kind):
                game, clock = make_game(17000.0)
                _, data = fresh_state("classic", best_times={"easy": 3, "classic": 8, "expert": 70}, clock=clock)
                if kind == "correct":
                    row, col = first_empty(data)
                    value = data["solution"][row * data["size"] + col]
                else:
                    row, col, value = find_nonconflicting_wrong(data)
                game.advance(data, {"action": "set", "row": row, "col": col, "value": value}, None)
                clock.advance(4.0)
                before = copy.deepcopy(data)
                turn = game.advance(data, {"action": "level", "value": "easy"}, RecordingRng())
                self.assertFalse(turn.finished)
                self.assertIn("锁定", turn.facts)
                self.assertIn("没有改动棋盘", turn.facts)
                self.assertEqual(data, before)
                self.assertEqual(data["difficulty"], "classic")
                self.assertEqual(game.public(data)["elapsed"], 4)
                self.assertEqual(game.public(data)["best_times"],
                                 {"easy": 3, "classic": 8, "expert": 70})
        # Once finished or stopped, level also changes nothing.
        game, clock = make_game(18000.0)
        _, data = fresh_state("easy", clock=clock)
        fill_correct(game, clock, data)
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "level", "value": "expert"}, RecordingRng())
        self.assertEqual(data, before)
        self.assertIn("结束", turn.facts)
        self.assertFalse(turn.finished)

    def test_terminal_states_reject_board_edits_and_repeat_terminal_turns(self):
        game, clock = make_game(19000.0)
        _, won = fresh_state("easy", clock=clock)
        fill_correct(game, clock, won)
        before = copy.deepcopy(won)
        for payload in ({"action": "set", "row": 0, "col": 0, "value": 1},
                        {"action": "erase", "row": 0, "col": 0},
                        {"action": "undo"}, {"action": "reset"}):
            turn = game.advance(won, payload, None)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "puzzle_win")
            self.assertEqual(won, before)
        self.assertFalse(game.public(won)["undo_available"])
        # Concede on an already won round preserves puzzle_win.
        turn = game.concede(won)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(won, before)

        game2, clock2 = make_game(20000.0)
        _, stopped = fresh_state("classic", clock=clock2)
        row, col = first_empty(stopped)
        game2.advance(stopped, {"action": "set", "row": row, "col": col,
                                "value": stopped["solution"][row * stopped["size"] + col]}, None)
        clock2.advance(3.0)
        game2.concede(stopped)
        stopped_before = copy.deepcopy(stopped)
        for payload in ({"action": "set", "row": 0, "col": 0, "value": 1},
                        {"action": "erase", "row": 0, "col": 0},
                        {"action": "undo"}, {"action": "reset"}):
            turn = game2.advance(stopped, payload, None)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "stopped")
            self.assertEqual(stopped, stopped_before)
        turn = game2.hint(stopped)
        self.assertFalse(turn.finished)
        self.assertEqual(stopped, stopped_before)
        self.assertEqual(game2.public(stopped)["undo_available"], False)


# --------------------------------------------------------------------------- #
# 4. Timing and pause hooks
# --------------------------------------------------------------------------- #


class TestTimingAndPause(unittest.TestCase):
    def _started_state(self, start=1000.0):
        game, clock = make_game(start)
        _, data = fresh_state(clock=clock)
        row, col = first_empty(data)
        game.advance(data, {"action": "set", "row": row, "col": col,
                            "value": data["solution"][row * data["size"] + col]}, None)
        return game, clock, data

    def test_timer_starts_only_on_first_accepted_set(self):
        game, clock = make_game(300.0)
        _, data = fresh_state(clock=clock)
        clock.advance(25.0)
        self.assertEqual(game.public(data)["elapsed"], 0)
        self.assertIsNone(game.public(data)["started_at"])
        game.hint(data)
        clock.advance(25.0)
        self.assertEqual(game.public(data)["elapsed"], 0)
        game.advance(data, {"action": "level", "value": "easy"}, RecordingRng())
        clock.advance(25.0)
        self.assertEqual(game.public(data)["elapsed"], 0)
        # Refused moves do not start the clock either.
        row, col = first_empty(data)
        game.advance(data, {"action": "set", "row": row, "col": col, "value": 0}, None)
        clock.advance(25.0)
        self.assertEqual(game.public(data)["elapsed"], 0)
        # First accepted set starts it at the current clock value.
        game.advance(data, {"action": "set", "row": row, "col": col,
                            "value": data["solution"][row * data["size"] + col]}, None)
        self.assertEqual(data["started_at"], clock.t)
        clock.advance(12.9)
        self.assertEqual(game.public(data)["elapsed"], 12)

    def test_pause_freezes_and_resume_excludes_the_paused_span(self):
        game, clock, data = self._started_state(1000.0)
        clock.advance(12.4)  # t = 1012.4, elapsed 12
        board_before = list(data["board"])
        self.assertEqual(game.public(data)["elapsed"], 12)
        game.on_pause(data, 1012.4)
        self.assertEqual(data["paused_at"], 1012.4)
        clock.advance(50.0)  # t = 1062.4
        view = game.public(data)
        self.assertEqual(view["elapsed"], 12)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["board"], board_before)
        self.assertEqual(data["status"], "playing")
        # Repeated pause notifications are idempotent.
        game.on_pause(data, 1020.0)
        self.assertEqual(data["paused_at"], 1012.4)
        game.on_pause(data, 1100.0)
        self.assertEqual(data["paused_at"], 1012.4)
        # Resume shifts started_at by the paused span and clears the marker.
        game.on_resume(data, 1062.4)
        self.assertIsNone(data["paused_at"])
        self.assertAlmostEqual(data["started_at"], 1000.0 + 50.0)
        self.assertEqual(data["board"], board_before)
        self.assertEqual(game.public(data)["elapsed"], 12)
        clock.advance(0.5)  # t = 1062.9, elapsed 12
        self.assertEqual(game.public(data)["elapsed"], 12)
        clock.advance(0.5)  # t = 1063.4, elapsed 13
        self.assertEqual(game.public(data)["elapsed"], 13)
        # Repeated resume and resume without pause are no-ops.
        started = data["started_at"]
        game.on_resume(data, 1200.0)
        game.on_resume(data, 1300.0)
        self.assertEqual(data["started_at"], started)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(game.public(data)["elapsed"], 13)

    def test_pause_before_start_or_after_end_is_ignored(self):
        game, clock = make_game(400.0)
        _, ready = fresh_state(clock=clock)
        game.on_pause(ready, 500.0)
        self.assertIsNone(ready["paused_at"])
        self.assertEqual(game.public(ready)["elapsed"], 0)
        clock.advance(5.0)
        game.on_resume(ready, 505.0)
        self.assertIsNone(ready["paused_at"])
        self.assertIsNone(ready["started_at"])
        # On a finished round: no pause marker, elapsed stays frozen.
        game2, clock2, data = self._started_state(100.0)
        clock2.advance(4.0)
        fill_correct(game2, clock2, data)
        self.assertEqual(data["status"], "finished")
        won_view = game2.public(data)
        game2.on_pause(data, clock2.t + 1.0)
        self.assertIsNone(data["paused_at"])
        clock2.advance(100.0)
        self.assertEqual(game2.public(data)["elapsed"], won_view["elapsed"])
        # On a stopped round: same.
        game3, clock3, data3 = self._started_state(100.0)
        clock3.advance(6.0)
        game3.concede(data3)
        stopped_elapsed = game3.public(data3)["elapsed"]
        game3.on_pause(data3, clock3.t + 1.0)
        self.assertIsNone(data3["paused_at"])
        self.assertEqual(game3.public(data3)["elapsed"], stopped_elapsed)

    def test_invalid_timestamps_and_repeated_hooks_are_tolerated(self):
        game, clock, data = self._started_state(1000.0)
        clock.advance(3.0)
        for bad in (None, "now", True, float("nan"), float("inf"), -float("inf"), [], {}):
            with self.subTest(now=repr(bad)[:20]):
                before = copy.deepcopy(data)
                game.on_pause(data, bad)
                self.assertEqual(data, before)
        # A pause earlier than started_at is ignored.
        game.on_pause(data, 999.0)
        self.assertIsNone(data["paused_at"])
        game.on_pause(data, 1003.0)
        self.assertEqual(data["paused_at"], 1003.0)
        for bad in (None, "later", True, float("nan"), float("inf")):
            with self.subTest(resume_now=repr(bad)[:20]):
                before = copy.deepcopy(data)
                game.on_resume(data, bad)
                self.assertEqual(data, before)  # keeps the frozen marker
        # Malformed paused markers are simply cleared by a resume.
        data["paused_at"] = "not-a-time"
        game.on_resume(data, 1010.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1000.0)
        # A stale marker from before the round started is dropped.
        data["paused_at"] = 900.0
        game.on_resume(data, 1010.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1000.0)

    def test_board_edits_after_pause_do_not_count_paused_time(self):
        game, clock, data = self._started_state(2000.0)
        clock.advance(5.0)  # 2005.0
        game.on_pause(data, 2005.0)
        clock.advance(40.0)  # 2045.0 while "paused"
        row, col = first_empty(data)
        # A defensive direct edit while a frozen marker exists resumes the clock first.
        game.advance(data, {"action": "set", "row": row, "col": col,
                            "value": data["solution"][row * data["size"] + col]}, None)
        self.assertIsNone(data["paused_at"])
        self.assertAlmostEqual(data["started_at"], 2045.0 - 5.0)  # 2040.0 → elapsed 5
        self.assertEqual(game.public(data)["elapsed"], 5)
        self.assertEqual(data["attempts"], 2)
        clock.advance(2.0)
        self.assertEqual(game.public(data)["elapsed"], 7)

    def test_elapsed_is_frozen_while_paused_and_on_concede(self):
        game, clock, data = self._started_state(5000.0)
        clock.advance(9.9)  # 5009.9 → elapsed 9
        game.on_pause(data, 5009.9)
        self.assertEqual(game.public(data)["elapsed"], 9)
        clock.advance(100.0)
        self.assertEqual(game.public(data)["elapsed"], 9)
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        view = game.public(data)
        self.assertEqual(view["elapsed"], 9)
        self.assertIsNone(data["paused_at"])
        self.assertAlmostEqual(data["ended_at"], 5009.9)
        self.assertEqual(view["status"], "stopped")
        self.assertFalse(view["completed"])
        self.assertTrue(view["finished"])
        clock.advance(100.0)
        self.assertEqual(game.public(data)["elapsed"], 9)
        self.assertIsNone(view["best_time"])
        self.assertIsNone(view["best_times"]["classic"])

    def test_concede_from_ready_and_playing(self):
        game, clock = make_game(6000.0)
        _, ready = fresh_state(clock=clock)
        turn = game.concede(ready)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "stopped")
        view = game.public(ready)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertFalse(view["completed"])
        self.assertTrue(view["finished"])
        self.assertEqual(view["elapsed"], 0)
        self.assertEqual(view["board"], view["puzzle"])
        self.assertIsNone(view["started_at"])
        self.assertEqual(view["best_times"], {"easy": None, "classic": None, "expert": None})
        self.assertFalse(view["new_best"])
        self.assertEqual(view["last_event"]["type"], "stopped")
        self.assertFalse(view["undo_available"])
        self.assertNotIn("solution", view)

        game2, clock2 = make_game(7000.0)
        _, data = fresh_state("classic", clock=clock2)
        row, col, wrong = find_nonconflicting_wrong(data)
        game2.advance(data, {"action": "set", "row": row, "col": col, "value": wrong}, None)
        clock2.advance(7.8)
        board_before = list(data["board"])
        turn = game2.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        view = game2.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["board"], board_before)
        self.assertEqual(view["elapsed"], 7)
        self.assertEqual(view["attempts"], 1)
        self.assertEqual(view["mistakes"], 1)
        self.assertEqual(view["wrong"], [row * data["size"] + col])
        self.assertEqual(view["outcome"], "stopped")
        self.assertIsNone(view["best_time"])
        self.assertFalse(view["new_best"])
        self.assertFalse(view["completed"])
        self.assertTrue(view["finished"])
        self.assertIn("收在这里", turn.facts)
        self.assertIn("7", turn.facts)
        self.assertNotIn("solution", view)
        # A second concede keeps the original state and outcome.
        before = copy.deepcopy(data)
        turn = game2.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data, before)

    def test_pause_is_transparent_to_hint_and_timer(self):
        game, clock, data = self._started_state(8000.0)
        clock.advance(2.0)
        game.on_pause(data, 8002.0)
        clock.advance(30.0)
        before_board = list(data["board"])
        turn = game.hint(data)
        self.assertFalse(turn.finished)
        self.assertEqual(data["board"], before_board)
        self.assertEqual(data["paused_at"], 8002.0)  # hint does not resume the clock
        self.assertEqual(game.public(data)["elapsed"], 2)
        self.assertIsNotNone(data["hint"])


# --------------------------------------------------------------------------- #
# 5. Hints
# --------------------------------------------------------------------------- #


class TestHints(unittest.TestCase):
    def test_hint_on_ready_does_not_start_timer_lock_level_or_touch_board(self):
        game, clock = make_game(1000.0)
        _, data = fresh_state(clock=clock)
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn("提示", turn.facts)
        self.assertIn("不计步", turn.facts)
        self.assertEqual(data["board"], before["board"])
        self.assertEqual(data["status"], "ready")
        self.assertIsNone(data["started_at"])
        self.assertEqual(data["attempts"], 0)
        self.assertEqual(data["mistakes"], 0)
        self.assertEqual(data["history"], [])
        self.assertFalse(game._level_locked(data))
        view = game.public(data)
        hint = view["hint"]
        self.assertEqual(set(hint), {"row", "col", "value", "text"})
        size = data["size"]
        self.assertEqual(data["board"][hint["row"] * size + hint["col"]], 0)
        self.assertEqual(hint["value"], data["solution"][hint["row"] * size + hint["col"]])
        self.assertIn(f"第 {hint['row'] + 1} 行第 {hint['col'] + 1} 列", hint["text"])
        self.assertIn(str(hint["value"]), hint["text"])
        self.assertEqual(view["last_event"], {"seq": 1, "type": "hint", "row": hint["row"],
                                              "col": hint["col"], "value": hint["value"]})
        self.assertEqual(view["elapsed"], 0)
        self.assertIsNone(view["last_move"])
        self.assertTrue(view["hint"] is not None)
        clock.advance(20.0)
        self.assertEqual(game.public(data)["elapsed"], 0)
        # Hints do not create undo history.
        self.assertFalse(game.public(data)["undo_available"])

    def test_repeated_hints_rotate_through_every_empty_cell(self):
        game, clock = make_game(1100.0)
        _, data = fresh_state("classic", clock=clock)
        size = data["size"]
        empties = [index for index, value in enumerate(data["board"]) if value == 0]
        seen = []
        for _ in range(len(empties) + 2):
            turn = game.hint(data)
            self.assertIn("提示", turn.facts)
            view = game.public(data)
            hint = view["hint"]
            index = hint["row"] * size + hint["col"]
            self.assertIn(index, empties)
            self.assertEqual(data["board"][index], 0)
            self.assertEqual(hint["value"], data["solution"][index])
            seen.append(index)
        # First len(empties) hints cover every empty cell exactly once, then wrap.
        self.assertEqual(seen[:len(empties)], empties)
        self.assertEqual(seen[len(empties):], empties[:2])
        self.assertEqual(len(set(seen[:len(empties)])), len(empties))
        self.assertEqual(data["hint_count"], len(empties) + 2)
        self.assertEqual(data["attempts"], 0)
        self.assertEqual(data["mistakes"], 0)
        self.assertIsNone(data["started_at"])
        self.assertEqual(data["event_seq"], len(empties) + 2)
        self.assertEqual(view["last_event"]["type"], "hint")

    def test_next_accepted_set_clears_hint_but_refused_moves_keep_it(self):
        game, clock, data = self._ready_state_with_hint()
        size = data["size"]
        hint = dict(data["hint"])
        # Refused/bad input leaves the hint untouched.
        for payload in ({"action": "set", "row": hint["row"], "col": hint["col"], "value": 0},
                        {"action": "set", "row": 99, "col": 0, "value": 1},
                        {"action": "erase", "row": hint["row"], "col": hint["col"]},
                        "not json", {"action": "level", "value": "nightmare"}):
            game.advance(data, payload, RecordingRng())
            self.assertEqual(data["hint"], hint)
        # A valid but conflicting set is refused and keeps the hint.
        c_row, c_col, c_value = find_conflicting_move(data)
        game.advance(data, {"action": "set", "row": c_row, "col": c_col, "value": c_value}, None)
        self.assertEqual(data["hint"], hint)
        # An accepted set (the hinted cell) clears the hint and starts the clock.
        clock.advance(3.0)
        turn = game.advance(data, {"action": "set", "row": hint["row"], "col": hint["col"],
                                   "value": hint["value"]}, None)
        self.assertFalse(turn.finished)
        self.assertIsNone(data["hint"])
        self.assertIsNone(game.public(data)["hint"])
        self.assertIsNotNone(data["started_at"])
        self.assertEqual(game.public(data)["last_event"]["type"], "set")
        self.assertEqual(data["attempts"], 1)
        # A later hint works on the remaining empties and rotates from the next one.
        game.hint(data)
        second = game.public(data)["hint"]
        self.assertNotEqual((second["row"], second["col"]), (hint["row"], hint["col"]))
        self.assertEqual(data["board"][second["row"] * size + second["col"]], 0)

    def _ready_state_with_hint(self):
        game, clock = make_game(1200.0)
        _, data = fresh_state(clock=clock)
        game.hint(data)
        return game, clock, data

    def test_erase_undo_and_reset_clear_the_hint(self):
        for action in ("erase", "undo", "reset"):
            with self.subTest(action=action):
                game, clock, data = self._ready_state_with_hint()
                size = data["size"]
                # Make a move so erase/undo have something to act on.
                row, col = first_empty(data)
                index = row * size + col
                game.advance(data, {"action": "set", "row": row, "col": col,
                                    "value": data["solution"][index]}, None)
                game.hint(data)
                self.assertIsNotNone(data["hint"])
                if action == "erase":
                    game.advance(data, {"action": "erase", "row": row, "col": col}, None)
                elif action == "undo":
                    game.advance(data, {"action": "undo"}, None)
                else:
                    game.advance(data, {"action": "reset"}, None)
                self.assertIsNone(data["hint"])
                self.assertIsNone(game.public(data)["hint"])

    def test_hints_never_change_attempts_mistakes_elapsed_or_history(self):
        game, clock = make_game(1300.0)
        _, data = fresh_state(clock=clock)
        row, col = first_empty(data)
        game.advance(data, {"action": "set", "row": row, "col": col,
                            "value": data["solution"][row * data["size"] + col]}, None)
        clock.advance(4.0)
        before = copy.deepcopy(data)
        for _ in range(5):
            game.hint(data)
        after = data
        for key in ("board", "attempts", "mistakes", "history", "started_at", "ended_at", "status", "best_times"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(game.public(data)["elapsed"], 4)
        self.assertEqual(len(after["history"]), len(before["history"]))
        self.assertEqual(after["event_seq"], before["event_seq"] + 5)
        self.assertEqual(game.public(data)["last_event"]["type"], "hint")

    def test_hint_prefers_empty_cells_then_falls_back_to_wrong_cells(self):
        game, clock = make_game(1400.0)
        _, data = fresh_state("easy", clock=clock)
        size = data["size"]
        # A forged full-but-wrong board (not reachable by legal play, but the
        # hint fallback must still be sensible and safe).
        data["board"] = list(data["solution"])
        wrong_index = next(index for index, flag in enumerate(data["given"]) if not flag)
        original = data["board"][wrong_index]
        replacement = 1 if original != 1 else 2
        data["board"][wrong_index] = replacement
        data["status"] = "playing"
        data["started_at"] = 1000.0
        game.on_pause(data, 1004.0)  # elapsed should remain frozen at 4; hint must not resume
        view = game.public(data)
        self.assertEqual(view["wrong"], [wrong_index])
        turn = game.hint(data)
        self.assertIn("没有空格", turn.facts)
        self.assertIn("正确数字", turn.facts)
        hint = game.public(data)["hint"]
        self.assertEqual((hint["row"], hint["col"]), divmod(wrong_index, size))
        self.assertEqual(hint["value"], data["solution"][wrong_index])
        self.assertNotEqual(hint["value"], replacement)
        self.assertEqual(data["board"][wrong_index], replacement)  # hint does not edit the board
        self.assertEqual(game.public(data)["elapsed"], 4)
        self.assertEqual(data["paused_at"], 1004.0)
        # Second fallback hint rotates through the wrong cells (sorted indices).
        second_wrong = next(index for index in range(size * size)
                            if not data["given"][index] and index != wrong_index)
        data["board"][second_wrong] = 1 if data["solution"][second_wrong] != 1 else 2
        wrong_cells = [index for index in range(size * size)
                       if data["board"][index] and not data["given"][index]
                       and data["board"][index] != data["solution"][index]]
        self.assertIn(wrong_index, wrong_cells)
        self.assertIn(second_wrong, wrong_cells)
        expected = wrong_cells[data["hint_count"] % len(wrong_cells)]
        game.hint(data)
        hint2 = game.public(data)["hint"]
        self.assertEqual((hint2["row"], hint2["col"]), divmod(expected, size))
        self.assertEqual(hint2["value"], data["solution"][expected])

    def test_hint_after_finish_or_stop_is_a_noop_message(self):
        game, clock = make_game(1500.0)
        _, data = fresh_state("easy", clock=clock)
        fill_correct(game, clock, data)
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertFalse(turn.finished)
        self.assertIn("完成", turn.facts)
        self.assertEqual(data, before)
        self.assertIsNone(game.public(data)["hint"])

        game2, clock2 = make_game(1600.0)
        _, stopped = fresh_state("easy", clock=clock2)
        game2.concede(stopped)
        before = copy.deepcopy(stopped)
        turn = game2.hint(stopped)
        self.assertFalse(turn.finished)
        self.assertIn("收起来", turn.facts)
        self.assertEqual(stopped, before)

    def test_hint_does_not_reveal_a_solution_value_directly_in_non_hint_fields(self):
        game, clock = make_game(1700.0)
        _, data = fresh_state("classic", clock=clock)
        game.hint(data)
        view = game.public(data)
        hint = view["hint"]
        size = data["size"]
        # `wrong` never contains the hint cell (it is empty) and is only indices.
        self.assertNotIn(hint["row"] * size + hint["col"], view["wrong"])
        # The only places carrying the revealed digit are hint and last_event(hint).
        allowed = {
            "hint": hint["value"],
            "last_event": view["last_event"].get("value"),
        }
        self.assertEqual(allowed["hint"], allowed["last_event"])
        self.assertEqual(view["last_event"]["type"], "hint")
        # Clearing the hint via a level switch removes the digit from last_event too.
        game.advance(data, {"action": "level", "value": "easy"}, RecordingRng())
        cleared = game.public(data)
        self.assertIsNone(cleared["hint"])
        self.assertNotIn("value", cleared["last_event"])
        self.assertEqual(cleared["last_event"]["type"], "level")


# --------------------------------------------------------------------------- #
# 6. Winning, best times and restart carry-over
# --------------------------------------------------------------------------- #


class TestWinAndBestTimes(unittest.TestCase):
    def test_win_sets_finished_outcome_and_best_time(self):
        game, clock = make_game(1000.0)
        _, data = fresh_state("easy", clock=clock)
        size = data["size"]
        empties = [index for index, value in enumerate(data["board"]) if value == 0]
        self.assertGreaterEqual(len(empties), 2)
        # First accepted set at t=1000.0 starts the timer.
        first = empties[0]
        r, c = divmod(first, size)
        game.advance(data, {"action": "set", "row": r, "col": c, "value": data["solution"][first]}, None)
        clock.t = 1003.7  # elapsed 3
        last_turn = None
        for index in empties[1:]:
            r, c = divmod(index, size)
            last_turn = game.advance(data, {"action": "set", "row": r, "col": c,
                                            "value": data["solution"][index]}, None)
        self.assertTrue(last_turn.finished)
        self.assertEqual(last_turn.outcome, "puzzle_win")
        self.assertTrue(last_turn.generated)
        self.assertIn("完成", last_turn.facts)
        self.assertIn("最佳用时", last_turn.facts)
        self.assertIn("刷新", last_turn.facts)
        self.assertEqual(data["status"], "finished")
        self.assertEqual(data["outcome"], "puzzle_win")
        self.assertEqual(data["ended_at"], 1003.7)
        self.assertEqual(data["attempts"], len(empties))
        self.assertEqual(data["mistakes"], 0)
        self.assertEqual(len(data["history"]), len(empties))
        view = game.public(data)
        self.assertEqual(view["status"], "finished")
        self.assertTrue(view["finished"])
        self.assertTrue(view["completed"])
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertEqual(view["board"], data["solution"])
        self.assertEqual(view["filled"], view["total"])
        self.assertEqual(view["empty"], 0)
        self.assertEqual(view["wrong"], [])
        self.assertEqual(view["elapsed"], 3)
        self.assertEqual(view["started_at"], 1000.0)
        self.assertEqual(view["best_time"], 3)
        self.assertEqual(view["best_times"], {"easy": 3, "classic": None, "expert": None})
        self.assertTrue(view["new_best"])
        self.assertFalse(view["undo_available"])
        self.assertTrue(view["difficulty_locked"])
        self.assertIsNone(view["hint"])
        last_index = empties[-1]
        last_row, last_col = divmod(last_index, size)
        last_value = data["solution"][last_index]
        self.assertEqual(view["last_event"], {"seq": len(empties), "type": "win",
                                              "row": last_row, "col": last_col, "value": last_value,
                                              "correct": True, "new_best": True})
        self.assertEqual(view["last_move"]["kind"], "set")
        self.assertEqual([item["best_time"] for item in view["difficulties"]], [3, None, None])
        self.assertEqual(json.loads(json.dumps(view, ensure_ascii=False, allow_nan=False)), view)
        # A second concede after a win preserves the win and its record.
        before = copy.deepcopy(data)
        game.concede(data)
        self.assertEqual(data, before)
        self.assertEqual(game.public(data)["best_time"], 3)

    def test_all_tiers_and_every_bank_entry_are_winnable_through_the_protocol(self):
        for difficulty in DIFFICULTY_ORDER:
            for entry in PUZZLE_BANK[difficulty]:
                with self.subTest(entry=entry["id"]):
                    clock = FakeClock(10000.0)
                    game = SudokuGame(clock=clock)
                    data = game._state_from_entry(entry, None)
                    empties = [index for index, value in enumerate(data["board"]) if value == 0]
                    size = data["size"]
                    last = None
                    for step, index in enumerate(empties):
                        row, col = divmod(index, size)
                        clock.advance(1.0)
                        last = game.advance(data, {"action": "set", "row": row, "col": col,
                                                   "value": data["solution"][index]}, None)
                        if step < len(empties) - 1:
                            self.assertFalse(last.finished, "finished before the board was full")
                    self.assertIsNotNone(last)
                    self.assertTrue(last.finished)
                    self.assertEqual(last.outcome, "puzzle_win")
                    view = game.public(data)
                    self.assertEqual(view["status"], "finished")
                    self.assertEqual(view["board"], list(entry["solution"]))
                    expected_elapsed = len(empties) - 1  # first set starts, each later set +1s
                    self.assertEqual(view["elapsed"], expected_elapsed)
                    self.assertEqual(view["best_time"], max(1, expected_elapsed))
                    self.assertTrue(view["new_best"])
                    self.assertEqual(view["mistakes"], 0)
                    self.assertEqual(view["attempts"], len(empties))
                    self.assertEqual(view["difficulty"], difficulty)

    def test_no_early_win_before_the_last_cell_is_filled(self):
        game, clock = make_game(2000.0)
        _, data = fresh_state("classic", clock=clock)
        size = data["size"]
        empties = [index for index, value in enumerate(data["board"]) if value == 0]
        for index in empties[:-1]:
            r, c = divmod(index, size)
            clock.advance(0.5)
            turn = game.advance(data, {"action": "set", "row": r, "col": c,
                                       "value": data["solution"][index]}, None)
            self.assertFalse(turn.finished)
            view = game.public(data)
            self.assertEqual(view["status"], "playing")
            self.assertFalse(view["completed"])
            self.assertFalse(view["finished"])
            self.assertIsNone(view["best_time"])
        midway = game.public(data)
        self.assertTrue(midway["undo_available"])
        self.assertEqual(midway["empty"], 1)
        self.assertEqual(midway["filled"], midway["total"] - 1)
        last = empties[-1]
        r, c = divmod(last, size)
        turn = game.advance(data, {"action": "set", "row": r, "col": c,
                                   "value": data["solution"][last]}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(game.public(data)["best_time"], max(1, game.public(data)["elapsed"]))

    def test_mistakes_do_not_prevent_a_win_and_are_counted(self):
        game, clock = make_game(3000.0)
        _, data = fresh_state("classic", clock=clock)
        size = data["size"]
        row, col, wrong = find_nonconflicting_wrong(data)
        index = row * size + col
        game.advance(data, {"action": "set", "row": row, "col": col, "value": wrong}, None)
        clock.advance(1.0)
        game.advance(data, {"action": "set", "row": row, "col": col,
                            "value": data["solution"][index]}, None)
        clock.advance(1.0)
        last = fill_correct(game, clock, data)
        self.assertTrue(last.finished)
        view = game.public(data)
        self.assertEqual(view["status"], "finished")
        self.assertEqual(view["mistakes"], 1)
        # attempts = 2 on the first cell + one for every other empty cell
        self.assertEqual(view["attempts"], 2 + (view["total"] - view["clues"] - 1))
        self.assertEqual(view["wrong"], [])
        self.assertEqual(view["best_time"], view["elapsed"])
        self.assertGreaterEqual(view["best_time"], 1)

    def test_best_time_minimum_is_one_second(self):
        clock = FakeClock(5000.0)
        game = SudokuGame(clock=clock)
        data = game._state_from_entry(PUZZLE_BANK["easy"][0], None)
        empties = [index for index, value in enumerate(data["board"]) if value == 0]
        size = data["size"]
        for index in empties:
            row, col = divmod(index, size)
            clock.advance(0.05)  # whole round comfortably under one second
            last = game.advance(data, {"action": "set", "row": row, "col": col,
                                       "value": data["solution"][index]}, None)
        self.assertTrue(last.finished)
        view = game.public(data)
        self.assertEqual(view["elapsed"], 0)
        self.assertEqual(view["best_time"], 1)
        self.assertTrue(view["new_best"])
        # A second, sub-second win does not improve the 1s record.
        before = copy.deepcopy(data)
        clock.advance(0.2)  # 0.2s later; elapsed 0 / floor still below minimum
        data2 = game.restart({}, random.Random(1), game.public(data))
        self.assertEqual(data2["best_times"]["easy"], 1)
        for index in [i for i, v in enumerate(data2["board"]) if v == 0]:
            row, col = divmod(index, data2["size"])
            clock.advance(0.02)
            last = game.advance(data2, {"action": "set", "row": row, "col": col,
                                        "value": data2["solution"][index]}, None)
        self.assertTrue(last.finished)
        view2 = game.public(data2)
        self.assertEqual(view2["best_time"], 1)
        self.assertFalse(view2["new_best"])
        self.assertEqual(game.public(before)["best_time"], 1)
        self.assertEqual(before["status"], "finished")

    def test_best_time_is_capped_at_24_hours(self):
        clock = FakeClock(0.0)
        game = SudokuGame(clock=clock)
        data = game._state_from_entry(PUZZLE_BANK["easy"][0], None)
        empties = [index for index, value in enumerate(data["board"]) if value == 0]
        size = data["size"]
        # Fill all but the last empty cell during the first instant: the first
        # accepted set starts the clock at t=0.
        for index in empties[:-1]:
            row, col = divmod(index, size)
            last = game.advance(data, {"action": "set", "row": row, "col": col,
                                       "value": data["solution"][index]}, None)
            self.assertFalse(last.finished)
        self.assertFalse(last.finished)
        self.assertEqual(data["started_at"], 0.0)
        # Win 24h + 500s later: elapsed is reported honestly, the record is capped.
        clock.t = MAX_BEST_TIME + 500.0  # 86900s > 86400
        index = empties[-1]
        row, col = divmod(index, size)
        last = game.advance(data, {"action": "set", "row": row, "col": col,
                                   "value": data["solution"][index]}, None)
        self.assertTrue(last.finished)
        view = game.public(data)
        self.assertEqual(view["status"], "finished")
        self.assertEqual(view["elapsed"], MAX_BEST_TIME + 500)
        self.assertEqual(view["best_time"], MAX_BEST_TIME)
        self.assertTrue(view["new_best"])
        self.assertEqual(view["best_times"]["easy"], MAX_BEST_TIME)

    def _play_easy_round(self, game, clock, previous_view, duration):
        """Start via restart (keeps best times) and win after *duration* seconds.

        The first accepted set starts the clock at a fresh base time and the
        winning set happens exactly ``duration`` seconds later.
        """
        data = game.restart({}, random.Random(7), previous_view)
        size = data["size"]
        start = clock.t + 100.0
        clock.t = start
        empties = [index for index, value in enumerate(data["board"]) if value == 0]
        last = None
        for step, index in enumerate(empties):
            if step == len(empties) - 1:
                clock.t = start + duration
            row, col = divmod(index, size)
            last = game.advance(data, {"action": "set", "row": row, "col": col,
                                       "value": data["solution"][index]}, None)
        self.assertIsNotNone(last)
        self.assertTrue(last.finished)
        return data, game.public(data)

    def test_better_time_updates_record_and_equal_or_slower_does_not(self):
        clock = FakeClock(1000.0)
        game = SudokuGame(clock=clock)
        prev = {"difficulty": "easy"}
        # Round 1: 40s → first record.
        data, view = self._play_easy_round(game, clock, prev, 40)
        self.assertEqual(view["elapsed"], 40)
        self.assertEqual(view["best_time"], 40)
        self.assertTrue(view["new_best"])
        self.assertEqual(view["best_times"], {"easy": 40, "classic": None, "expert": None})
        prev = view
        # Round 2: 25.9s → floor 25 → strictly better.
        data, view = self._play_easy_round(game, clock, prev, 25.9)
        self.assertEqual(view["elapsed"], 25)
        self.assertEqual(view["best_time"], 25)
        self.assertTrue(view["new_best"])
        self.assertEqual(view["best_times"], {"easy": 25, "classic": None, "expert": None})
        prev = view
        # Round 3: even slower → not a new record.
        data, view = self._play_easy_round(game, clock, prev, 33)
        self.assertEqual(view["best_time"], 25)
        self.assertFalse(view["new_best"])
        self.assertEqual(view["best_times"], {"easy": 25, "classic": None, "expert": None})
        prev = view
        # Round 4: equal to the record → not strictly better → no new record.
        data, view = self._play_easy_round(game, clock, prev, 25.2)
        self.assertEqual(view["elapsed"], 25)
        self.assertEqual(view["best_time"], 25)
        self.assertFalse(view["new_best"])
        self.assertEqual(view["best_times"], {"easy": 25, "classic": None, "expert": None})
        prev = view
        # Round 5: 9s → new record.
        data, view = self._play_easy_round(game, clock, prev, 9)
        self.assertEqual(view["elapsed"], 9)
        self.assertEqual(view["best_time"], 9)
        self.assertTrue(view["new_best"])
        self.assertEqual(view["mistakes"], 0)
        self.assertEqual(view["best_times"], {"easy": 9, "classic": None, "expert": None})

    def test_best_times_are_per_difficulty(self):
        clock = FakeClock(1000.0)
        game = SudokuGame(clock=clock)
        rng = RecordingRng(pick="first")
        data = game.start({}, rng)
        # Win classic in 30 seconds.
        empties = [i for i, v in enumerate(data["board"]) if v == 0]
        start = clock.t
        for n, index in enumerate(empties):
            row, col = divmod(index, data["size"])
            if n == len(empties) - 1:
                clock.t = start + 30
            last = game.advance(data, {"action": "set", "row": row, "col": col,
                                       "value": data["solution"][index]}, None)
        self.assertTrue(last.finished)
        view = game.public(data)
        self.assertEqual(view["best_times"], {"easy": None, "classic": 30, "expert": None})
        # Restart → keep classic record; switch to easy and win in 5 seconds.
        data2 = game.restart({}, rng, view)
        self.assertEqual(data2["difficulty"], "classic")  # previous difficulty kept
        self.assertEqual(game.public(data2)["best_times"], {"easy": None, "classic": 30, "expert": None})
        game.advance(data2, {"action": "level", "value": "easy"}, rng)
        self.assertEqual(game.public(data2)["best_times"], {"easy": None, "classic": 30, "expert": None})
        clock.t = 2000.0
        start = clock.t
        empties = [i for i, v in enumerate(data2["board"]) if v == 0]
        for n, index in enumerate(empties):
            row, col = divmod(index, data2["size"])
            if n == len(empties) - 1:
                clock.t = start + 5
            last = game.advance(data2, {"action": "set", "row": row, "col": col,
                                        "value": data2["solution"][index]}, None)
        self.assertTrue(last.finished)
        view2 = game.public(data2)
        self.assertEqual(view2["best_times"], {"easy": 5, "classic": 30, "expert": None})
        self.assertEqual(view2["best_time"], 5)
        self.assertTrue(view2["new_best"])
        # Restart keeps both records and the current (easy) difficulty.
        data3 = game.restart({}, rng, view2)
        self.assertEqual(data3["difficulty"], "easy")
        view3 = game.public(data3)
        self.assertEqual(view3["best_times"], {"easy": 5, "classic": 30, "expert": None})
        self.assertEqual(view3["best_time"], 5)
        self.assertEqual([item["best_time"] for item in view3["difficulties"]], [5, 30, None])
        self.assertEqual(view3["status"], "ready")
        self.assertFalse(view3["new_best"])

    def test_concede_never_writes_a_best_time(self):
        game, clock = make_game(4000.0)
        best = {"easy": 8, "classic": 20, "expert": 60}
        _, data = fresh_state("easy", best_times=best, clock=clock)
        row, col = first_empty(data)
        game.advance(data, {"action": "set", "row": row, "col": col,
                            "value": data["solution"][row * data["size"] + col]}, None)
        clock.advance(3.0)
        game.concede(data)
        view = game.public(data)
        self.assertEqual(view["best_times"], best)
        self.assertEqual(view["best_time"], 8)
        self.assertFalse(view["new_best"])
        self.assertEqual(view["status"], "stopped")
        self.assertFalse(view["completed"])


# --------------------------------------------------------------------------- #
# 7. restart: strict previous_view whitelist
# --------------------------------------------------------------------------- #


class TestRestartWhitelist(unittest.TestCase):
    def test_restart_keeps_valid_difficulty_and_best_times(self):
        game, clock = make_game(1000.0)
        previous = {
            "difficulty": "expert",
            "best_times": {"easy": 7, "classic": 88, "expert": 321},
            "difficulty_name": "挑战",
            "best_time": 321,
            "new_best": True,
            "status": "finished",
            "outcome": "puzzle_win",
            "elapsed": 321,
            "started_at": 1.0,
            "hint": {"row": 0, "col": 0, "value": 9, "text": "x"},
            "board": [1] * 81,
            "puzzle": [1] * 81,
            "given": [True] * 81,
            "wrong": [0, 1],
            "undo_available": True,
            "last_move": {"kind": "set", "row": 0, "col": 0, "value": 1},
            "last_event": {"seq": 99, "type": "win"},
            "solution": [9] * 81,
            "history": [{"row": 0, "col": 0, "before": 0, "after": 9}],
            "puzzle_id": "expert-12",
            "attempts": 81,
            "mistakes": 5,
        }
        data = game.restart({}, RecordingRng(pick="last"), previous)
        view = game.public(data)
        self.assertEqual(data["difficulty"], "expert")
        self.assertEqual(view["difficulty"], "expert")
        self.assertEqual(len(data["puzzle"]), 81)
        self.assertIn(data["puzzle_id"], {entry["id"] for entry in PUZZLE_BANK["expert"]})
        self.assertEqual(data["board"], data["puzzle"])
        self.assertEqual(data["given"], [value != 0 for value in data["puzzle"]])
        self.assertEqual(data["status"], "ready")
        self.assertEqual(view["elapsed"], 0)
        self.assertIsNone(view["started_at"])
        self.assertIsNone(view["hint"])
        self.assertIsNone(view["last_move"])
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.assertEqual(view["attempts"], 0)
        self.assertEqual(view["mistakes"], 0)
        self.assertEqual(view["wrong"], [])
        self.assertFalse(view["new_best"])
        self.assertFalse(view["undo_available"])
        self.assertEqual(view["best_times"], {"easy": 7, "classic": 88, "expert": 321})
        self.assertEqual(view["best_time"], 321)
        self.assertEqual([item["best_time"] for item in view["difficulties"]], [7, 88, 321])
        self.assertEqual(view["puzzle"], data["puzzle"])
        self.assertNotEqual(view["puzzle"], [1] * 81)
        self.assertEqual(data["history"], [])
        # The new round really is a fresh bank puzzle consistent with its own solution.
        self.assertEqual(game.public(data)["clues"], sum(1 for value in data["puzzle"] if value))

    def test_restart_previous_difficulty_must_be_a_plain_whitelisted_string(self):
        invalid = [
            None, {}, [], "expert", 1, True, False, [], ("classic",), object(),
        ]
        for previous in invalid + [
            {}, {"difficulty": None}, {"difficulty": 1}, {"difficulty": True},
            {"difficulty": "nightmare"}, {"difficulty": "Easy"}, {"difficulty": "轻松"},
            {"difficulty": " classic"}, {"difficulty": ["expert"]},
            {"difficulty": {"id": "expert"}}, {"difficulty": "expert ", "best_times": {}},
        ]:
            with self.subTest(previous=repr(previous)[:40]):
                game, clock = make_game()
                data = game.restart({}, RecordingRng(pick="first"), previous)
                self.assertEqual(data["difficulty"], "classic")
                self.assertEqual(game.public(data)["difficulty"], "classic")
                self.assertEqual(len(data["puzzle"]), 36)

    def test_restart_previous_difficulty_is_preserved_when_valid(self):
        for difficulty, length in (("easy", 16), ("classic", 36), ("expert", 81)):
            with self.subTest(difficulty=difficulty):
                game, clock = make_game()
                data = game.restart({}, RecordingRng(pick="first"), {"difficulty": difficulty})
                self.assertEqual(data["difficulty"], difficulty)
                self.assertEqual(len(data["puzzle"]), length)
                self.assertEqual(game.public(data)["difficulty_name"], DIFFICULTIES[difficulty]["name"])
                self.assertEqual([item["id"] for item in game.public(data)["difficulties"]],
                                 list(DIFFICULTY_ORDER))

    def test_restart_best_times_are_strictly_validated_per_tier(self):
        cases = [
            (None, {"easy": None, "classic": None, "expert": None}),
            ("not a dict", {"easy": None, "classic": None, "expert": None}),
            ([], {"easy": None, "classic": None, "expert": None}),
            ({"easy": 5, "classic": 100, "expert": 86400},
             {"easy": 5, "classic": 100, "expert": 86400}),
            ({"easy": 1, "classic": 86400}, {"easy": 1, "classic": 86400, "expert": None}),
            ({"easy": True, "classic": False, "expert": 0},
             {"easy": None, "classic": None, "expert": None}),
            ({"easy": -5, "classic": -1, "expert": 86401},
             {"easy": None, "classic": None, "expert": None}),
            ({"easy": 5.0, "classic": 10.5, "expert": 100.0},
             {"easy": None, "classic": None, "expert": None}),
            ({"easy": "10", "classic": "20", "expert": "30"},
             {"easy": None, "classic": None, "expert": None}),
            ({"easy": None, "classic": "12", "expert": [60]},
             {"easy": None, "classic": None, "expert": None}),
            ({"easy": 10 ** 100, "classic": {"sec": 3}, "expert": 59, "nightmare": 1, "extra": 2},
             {"easy": None, "classic": None, "expert": 59}),
            ({"easy": 0, "classic": 1, "expert": 86401},
             {"easy": None, "classic": 1, "expert": None}),
        ]
        for raw, expected in cases:
            with self.subTest(raw=repr(raw)[:60]):
                game, clock = make_game()
                data = game.restart({}, RecordingRng(pick="first"), {"difficulty": "easy", "best_times": raw})
                view = game.public(data)
                self.assertEqual(view["best_times"], expected)
                self.assertEqual(view["best_time"], expected["easy"])
                self.assertEqual([item["best_time"] for item in view["difficulties"]],
                                 [expected["easy"], expected["classic"], expected["expert"]])
        # best_time / difficulties from the old view are never trusted on their own
        game, clock = make_game()
        data = game.restart({}, RecordingRng(pick="first"), {
            "difficulty": "classic",
            "best_time": 3,
            "best_times": {"classic": None},
            "difficulties": [{"id": "classic", "best_time": 3}],
            "new_best": True,
        })
        view = game.public(data)
        self.assertIsNone(view["best_time"])
        self.assertIsNone(view["best_times"]["classic"])
        self.assertFalse(view["new_best"])
        self.assertEqual([item["best_time"] for item in view["difficulties"]], [None, None, None])

    def test_restart_has_no_side_effects_from_forged_round_state(self):
        game, clock = make_game(1000.0)
        previous = {
            "difficulty": "easy",
            "best_times": {"easy": 5, "classic": 6, "expert": 7},
            "status": "playing",
            "outcome": "puzzle_win",
            "started_at": 1.0,
            "elapsed": 999,
            "attempts": 9,
            "mistakes": 9,
            "board": [4] * 16,
            "puzzle": [4] * 16,
            "given": [True] * 16,
            "wrong": [0, 1, 2],
            "hint": {"row": 0, "col": 0, "value": 4, "text": "forged"},
            "new_best": True,
            "undo_available": True,
            "last_move": {"kind": "set", "row": 0, "col": 0, "value": 4},
            "last_event": {"seq": 123, "type": "win", "row": 0, "col": 0, "value": 4},
            "solution": [4] * 16,
            "history": [{}],
            "paused_at": 2.0,
            "ended_at": 3.0,
        }
        data = game.restart({}, RecordingRng(pick="first"), previous)
        view = game.public(data)
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(data["status"], "ready")
        self.assertEqual(view["status"], "ready")
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["board"], data["puzzle"])
        self.assertEqual(view["attempts"], 0)
        self.assertEqual(view["mistakes"], 0)
        self.assertEqual(view["wrong"], [])
        self.assertIsNone(view["hint"])
        self.assertFalse(view["new_best"])
        self.assertFalse(view["undo_available"])
        self.assertEqual(view["elapsed"], 0)
        self.assertIsNone(view["started_at"])
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.assertIsNone(view["last_move"])
        self.assertIsNone(data["paused_at"])
        self.assertIsNone(data["ended_at"])
        self.assertEqual(data["history"], [])
        self.assertEqual(view["best_times"], {"easy": 5, "classic": 6, "expert": 7})
        self.assertIn(data["puzzle_id"], {entry["id"] for entry in PUZZLE_BANK["easy"]})
        self.assertNotEqual(data["puzzle"], [4] * 16)
        self.assertIn(4, data["solution"])  # sanity: bank solution normal

    def test_restart_preserves_a_real_record_and_compares_against_it(self):
        clock = FakeClock(1000.0)
        game = SudokuGame(clock=clock)
        data = game._state_from_entry(PUZZLE_BANK["easy"][0], None)
        empties = [i for i, v in enumerate(data["board"]) if v == 0]
        start = clock.t
        for n, index in enumerate(empties):
            row, col = divmod(index, data["size"])
            if n == len(empties) - 1:
                clock.t = start + 20
            last = game.advance(data, {"action": "set", "row": row, "col": col,
                                       "value": data["solution"][index]}, None)
        self.assertTrue(last.finished)
        view = game.public(data)
        self.assertEqual(view["best_time"], 20)
        # Next round via the real restart path: slower (25s) → record stays 20.
        data2 = game.restart({}, random.Random(5), view)
        empties2 = [i for i, v in enumerate(data2["board"]) if v == 0]
        clock.t = 2000.0
        start = clock.t
        for n, index in enumerate(empties2):
            row, col = divmod(index, data2["size"])
            if n == len(empties2) - 1:
                clock.t = start + 25
            last = game.advance(data2, {"action": "set", "row": row, "col": col,
                                        "value": data2["solution"][index]}, None)
        self.assertTrue(last.finished)
        view2 = game.public(data2)
        self.assertEqual(view2["elapsed"], 25)
        self.assertEqual(view2["best_time"], 20)
        self.assertFalse(view2["new_best"])
        self.assertEqual(view2["best_times"]["easy"], 20)
        # Third round: 15s → beats 20.
        data3 = game.restart({}, random.Random(6), view2)
        empties3 = [i for i, v in enumerate(data3["board"]) if v == 0]
        clock.t = 3000.0
        start = clock.t
        for n, index in enumerate(empties3):
            row, col = divmod(index, data3["size"])
            if n == len(empties3) - 1:
                clock.t = start + 15
            last = game.advance(data3, {"action": "set", "row": row, "col": col,
                                        "value": data3["solution"][index]}, None)
        self.assertTrue(last.finished)
        view3 = game.public(data3)
        self.assertEqual(view3["best_time"], 15)
        self.assertTrue(view3["new_best"])
        self.assertEqual(view3["best_times"]["easy"], 15)


# --------------------------------------------------------------------------- #
# 8. Random puzzle selection
# --------------------------------------------------------------------------- #


class TestPuzzleSelection(unittest.TestCase):
    def test_start_and_restart_use_rng_and_avoid_the_previous_puzzle(self):
        game, clock = make_game()
        rng = RecordingRng(pick="last")
        ids = []
        data = game.start({}, rng)
        ids.append(data["puzzle_id"])
        self.assertEqual(len(rng.calls), 1)
        self.assertEqual(len(rng.calls[0]), len(PUZZLE_BANK["classic"]))
        view = game.public(data)
        for _ in range(5):
            data = game.restart({}, rng, view)
            ids.append(data["puzzle_id"])
            view = game.public(data)
        self.assertEqual(len(ids), 6)
        for first, second in zip(ids, ids[1:]):
            self.assertNotEqual(first, second)
        self.assertEqual(len(rng.calls), 6)
        _, second_call = rng.calls[0], rng.calls[1]
        self.assertEqual(len(second_call), len(PUZZLE_BANK["classic"]) - 1)
        self.assertNotIn(ids[0], {entry["id"] for entry in second_call})
        # With a fresh handler and the same seed, the sequence repeats exactly.
        other, _ = make_game()
        other_rng = RecordingRng(pick="last")
        other_data = other.start({}, other_rng)
        self.assertEqual(other_data["puzzle_id"], ids[0])
        previous_view = other.public(other_data)
        for expected in ids[1:]:
            other_data = other.restart({}, other_rng, previous_view)
            previous_view = other.public(other_data)
            self.assertEqual(other_data["puzzle_id"], expected)

    def test_bank_puzzles_are_all_reachable_and_respect_rng_choice(self):
        for difficulty in DIFFICULTY_ORDER:
            with self.subTest(difficulty=difficulty):
                game, clock = make_game()
                rng = RecordingRng(pick="first")
                data = game.start({}, rng)
                if data["difficulty"] != difficulty:
                    game.advance(data, {"action": "level", "value": difficulty}, rng)
                seen = {data["puzzle_id"]}
                previous = game.public(data)
                for _ in range(len(PUZZLE_BANK[difficulty]) * 3):
                    data = game.restart({}, random.Random(len(seen) * 31 + 7), previous)
                    self.assertEqual(data["difficulty"], difficulty)
                    self.assertIn(data["puzzle_id"], {entry["id"] for entry in PUZZLE_BANK[difficulty]})
                    seen.add(data["puzzle_id"])
                    previous = game.public(data)
                self.assertGreater(len(seen), 1)
                self.assertLessEqual(len(seen), len(PUZZLE_BANK[difficulty]))

    def test_recent_two_puzzles_are_skipped(self):
        game, clock = make_game()
        rng = RecordingRng(pick="last")
        first = game.start({}, rng)["puzzle_id"]
        data = game.restart({}, rng, {"difficulty": "classic"})
        second = data["puzzle_id"]
        self.assertNotEqual(first, second)
        data = game.restart({}, rng, game.public(data))
        third = data["puzzle_id"]
        self.assertNotIn(third, (first, second))
        self.assertEqual(len(rng.calls[2]), len(PUZZLE_BANK["classic"]) - 2)

    def test_hostile_or_missing_rng_never_breaks_a_new_round(self):
        class RaisingRng:
            def choice(self, seq):
                raise RuntimeError("boom")

        class WeirdRng:
            def choice(self, seq):
                return {"not": "a puzzle"}

        for rng in (RaisingRng(), WeirdRng(), None, object()):
            with self.subTest(rng=type(rng).__name__):
                game, clock = make_game()
                data = game.start({}, rng)
                view = game.public(data)
                self.assertIn(data["puzzle_id"], {entry["id"] for entry in PUZZLE_BANK["classic"]})
                self.assertEqual(view["status"], "ready")
                self.assertEqual(len(data["puzzle"]), 36)
                data2 = game.restart({}, rng, view)
                self.assertIn(data2["puzzle_id"], {entry["id"] for entry in PUZZLE_BANK["classic"]})

    def test_level_switch_consumes_rng_only_for_a_real_switch(self):
        game, clock = make_game()
        data = game._state_from_entry(PUZZLE_BANK["classic"][0], None)
        rng = RecordingRng(pick="first")
        # Same tier: no rng call, no change.
        before = copy.deepcopy(data)
        game.advance(data, {"action": "level", "value": "classic"}, rng)
        self.assertEqual(rng.calls, [])
        self.assertEqual(data, before)
        # Real switch: exactly one rng call; the chosen puzzle is first in candidates.
        game.advance(data, {"action": "level", "value": "easy"}, rng)
        self.assertEqual(len(rng.calls), 1)
        self.assertEqual(len(rng.calls[0]), len(PUZZLE_BANK["easy"]))
        self.assertEqual(data["puzzle_id"], rng.calls[0][0]["id"])
        # Switching back to classic must avoid the classic puzzle we came from.
        game.advance(data, {"action": "level", "value": "classic"}, rng)
        self.assertEqual(len(rng.calls), 2)
        self.assertNotIn(before["puzzle_id"], {entry["id"] for entry in rng.calls[1]})
        self.assertNotEqual(data["puzzle_id"], before["puzzle_id"])

    def test_creating_expert_rounds_is_fast(self):
        game, clock = make_game()
        data = game._state_from_entry(PUZZLE_BANK["expert"][0], None)
        started = time.perf_counter()
        for _ in range(50):
            data = game._state_from_entry(PUZZLE_BANK["expert"][0], None)
            view = game.public(data)
            self.assertEqual(view["size"], 9)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed / 50, 0.2, "creating an expert round should be far below 200ms")
        # Picking a new expert puzzle through start/level is equally cheap.
        rng = random.Random(20261222)
        started = time.perf_counter()
        for _ in range(50):
            new = game.restart({}, rng, {"difficulty": "expert"})
            self.assertEqual(new["difficulty"], "expert")
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed / 50, 0.2)


# --------------------------------------------------------------------------- #
# 9. Copy, describe_action, scene_details
# --------------------------------------------------------------------------- #


class TestCopyAndScene(unittest.TestCase):
    def test_opening_mentions_tier_board_controls_and_best(self):
        for difficulty in DIFFICULTY_ORDER:
            with self.subTest(difficulty=difficulty):
                game, clock = make_game()
                data = game._state_from_entry(PUZZLE_BANK[difficulty][0], {"easy": 9, "classic": 20, "expert": 90})
                turn = game.opening(data)
                self.assertIsInstance(turn, Turn)
                self.assertTrue(turn.generated)
                self.assertFalse(turn.finished)
                self.assertIn("数独", turn.facts)
                self.assertIn(DIFFICULTIES[difficulty]["name"], turn.facts)
                self.assertIn(f"{DIFFICULTIES[difficulty]['size']}×{DIFFICULTIES[difficulty]['size']}",
                              turn.facts)
                self.assertIn("提示", turn.facts)
                self.assertIn("更多", turn.facts)
                self.assertIn("最佳用时", turn.facts)
                self.assertIn("轻松 4×4", turn.facts)
                self.assertIn("经典 6×6", turn.facts)
                self.assertIn("挑战 9×9", turn.facts)
                self.assertGreater(len(turn.facts), 80)
                # A fresh round with no record says so; the opening never leaks a digit of the answer.
                fresh = game._state_from_entry(PUZZLE_BANK[difficulty][0], None)
                fresh_facts = game.opening(fresh).facts
                self.assertIn("还没有最佳纪录", fresh_facts)
                self.assertNotIn("solution", fresh_facts)
                # opening tolerates malformed data.
                self.assertIsInstance(game.opening({}).facts, str)
                self.assertIsInstance(game.opening(None).facts, str)

    def test_instructions_are_complete(self):
        game, clock = make_game()
        data = game.start({}, random.Random(3))
        text = game.instructions(data)
        self.assertIsInstance(text, str)
        self.assertGreater(len(text), 800)
        required = [
            "4×4", "2×2 宫", "6×6", "2 行 × 3 列宫", "9×9", "3×3 宫", "11–12", "16 个", "25 个",
            "唯一解", "validate_bank", "count_solutions", "rng", "固定精选题库", "30 题",
            "set", "erase", "undo", "reset", "level", "hint", "row",
            "冲突", "wrong", "mistakes", "attempts", "puzzle_win", "stopped", "concede",
            "started_at", "elapsed", "on_pause", "on_resume", "暂停", "hint_count",
            "best_times", "new_best", "86400", "previous_view", "严格白名单", "restart",
            "describe_action", "scene_details", "公开视图", "solution",
            "开始计时", "锁定", "重置", "再来一局", "提示",
        ]
        for word in required:
            self.assertIn(word, text, f"instructions should mention {word!r}")
        # Instructions for a specific tier state that tier's current info.
        text_easy = game.instructions(game._state_from_entry(PUZZLE_BANK["easy"][0], None))
        self.assertIn("轻松", text_easy)
        self.assertIn("4×4", text_easy)
        self.assertIsInstance(game.instructions(None), str)

    def test_describe_action(self):
        game, clock = make_game()
        _, data = fresh_state("classic", clock=clock)
        size = data["size"]
        given_index = next(index for index, flag in enumerate(data["given"]) if flag)
        grow, gcol = divmod(given_index, size)
        cases = [
            ({"action": "set", "row": 2, "col": 3, "value": 5}, "第 3 行第 4 列填入 5"),
            ({"row": 0, "col": 1, "value": 2}, "第 1 行第 2 列填入 2"),
            ({"type": "set", "row": 2, "col": 3, "value": 5}, "填入 5"),
            ({"action": "erase", "row": 4, "col": 0}, "擦除第 5 行第 1 列的数字"),
            ({"action": "undo"}, "撤销上一步数独操作"),
            ({"action": "reset"}, "重置当前数独题目"),
            ({"action": "level", "value": "easy"}, "切换到「轻松」难度（4×4）"),
            ({"action": "level", "value": "classic"}, "确认继续使用「经典」难度（6×6）"),
        ]
        for payload, expected in cases:
            with self.subTest(payload=payload):
                described = game.describe_action(data, _json(payload))
                self.assertIsInstance(described, str)
                self.assertIn(expected, described)
        self.assertIn("给定", game.describe_action(data, {"action": "set", "row": grow, "col": gcol, "value": 1}))
        self.assertIn("没有生效", game.describe_action(data, {"action": "set", "row": grow, "col": gcol, "value": 1}))
        self.assertIn("范围外", game.describe_action(data, {"action": "set", "row": -1, "col": 0, "value": 1}))
        self.assertIn("范围外", game.describe_action(data, {"action": "set", "row": 0, "col": 99, "value": 1}))
        self.assertIn("不符合", game.describe_action(data, {"action": "set", "row": 0, "col": 0, "value": 0}))
        self.assertIn("不符合", game.describe_action(data, {"action": "set", "row": 0, "col": 0, "value": 7}))
        self.assertIn("范围外", game.describe_action(data, {"action": "erase", "row": 6, "col": 0}))
        self.assertIn("无效", game.describe_action(data, "not json"))
        self.assertIn("无效", game.describe_action(data, None))
        self.assertIn("无效", game.describe_action(data, {"action": "level", "value": "nightmare"}))
        self.assertIn("无效", game.describe_action(data, {"action": "undo", "row": 0}))
        # A wrong-but-valid set describes the player's own digit and never hints at the answer.
        row, col, wrong = find_nonconflicting_wrong(data)
        text = game.describe_action(data, {"action": "set", "row": row, "col": col, "value": wrong})
        self.assertIn(f"第 {row + 1} 行第 {col + 1} 列", text)
        self.assertIn(f"填入 {wrong}", text)
        for phrase in ("正确", "应该", "答案", "solution"):
            self.assertNotIn(phrase, text)
        # Once a legal move locks the tier, describe_action reports the failed switch.
        game.advance(data, {"action": "set", "row": row, "col": col, "value": wrong}, None)
        self.assertIn("锁定", game.describe_action(data, {"action": "level", "value": "easy"}))
        self.assertIn("没有生效", game.describe_action(data, {"action": "level", "value": "easy"}))
        # Garbage never raises.
        for payload in (None, 3, 3.5, True, [], {}, b"x", "x" * 1000):
            self.assertIsInstance(game.describe_action(data, payload), str)
        for payload in BAD_PAYLOADS:
            self.assertIsInstance(game.describe_action(data, payload), str)

    def test_describe_action_for_each_tier_board_size(self):
        for difficulty in DIFFICULTY_ORDER:
            with self.subTest(difficulty=difficulty):
                game, clock = make_game()
                data = game._state_from_entry(PUZZLE_BANK[difficulty][0], None)
                size = data["size"]
                index = next(i for i, value in enumerate(data["board"]) if value == 0)
                row, col = divmod(index, size)
                text = game.describe_action(data, {"action": "set", "row": row, "col": col, "value": size})
                self.assertIn(f"第 {row + 1} 行第 {col + 1} 列填入 {size}", text)
                self.assertIn("范围外", game.describe_action(
                    data, {"action": "set", "row": size, "col": 0, "value": 1}))

    def test_scene_details_ready_playing_hint_finished_stopped(self):
        game, clock = make_game(1000.0)
        _, data = fresh_state("classic", clock=clock)
        details = game.scene_details(game.public(data))
        self.assertIsInstance(details, dict)
        self.assertIn("尚未开始", details["summary"])
        self.assertIn("数独", details["summary"])
        self.assertIn("经典", details["summary"])
        self.assertIn("6×6", details["summary"])
        self.assertIn("已填 16/36 格", details["summary"])
        self.assertIn("还剩 20 格", details["summary"])
        self.assertEqual(details["difficulty"], "classic")
        self.assertEqual(details["difficulty_name"], "经典")
        self.assertEqual((details["size"], details["clues"], details["filled"], details["empty"], details["total"]),
                         (6, 16, 16, 20, 36))
        self.assertEqual(details["progress"], "16/36")
        self.assertEqual(details["elapsed"], 0)
        self.assertEqual(details["attempts"], 0)
        self.assertEqual(details["mistakes"], 0)
        self.assertEqual(details["status"], "ready")
        self.assertEqual(details["outcome"], "")
        self.assertIsNone(details["best_time"])
        self.assertFalse(details["new_best"])
        self.assertEqual(details["hint"], "")
        self.assertEqual(details["last_action"], "尚未开始")

        # Playing state with a wrong entry, a hint and best time carried in.
        game2, clock2 = make_game(2000.0)
        _, data = fresh_state("classic", best_times={"classic": 44}, clock=clock2)
        row, col, wrong = find_nonconflicting_wrong(data)
        game2.advance(data, {"action": "set", "row": row, "col": col, "value": wrong}, None)
        clock2.advance(12.4)
        before_hint = game2.scene_details(game2.public(data))
        self.assertIn("最近动作", before_hint["summary"])
        self.assertIn(f"第 {row + 1} 行第 {col + 1} 列", before_hint["last_action"])
        self.assertIn("填入", before_hint["last_action"])
        game2.hint(data)
        view = game2.public(data)
        details = game2.scene_details(view)
        self.assertIn("对局进行中", details["summary"])
        self.assertIn("已填 17/36 格", details["summary"])
        self.assertIn("还剩 19 格", details["summary"])
        self.assertIn("00:12", details["summary"])
        self.assertIn("失误 1 次", details["summary"])
        self.assertIn("填入 1 次", details["summary"])
        self.assertEqual(details["status"], "playing")
        self.assertEqual(details["filled"], 17)
        self.assertEqual(details["empty"], 19)
        self.assertEqual(details["elapsed"], 12)
        self.assertEqual(details["attempts"], 1)
        self.assertEqual(details["mistakes"], 1)
        self.assertEqual(details["best_time"], 44)
        self.assertIn("最近动作", details["summary"])
        self.assertIn("提示", details["last_action"])
        hint = view["hint"]
        self.assertIn("提示", details["summary"])
        self.assertEqual(details["hint"], hint["text"])
        self.assertIn(f"第 {hint['row'] + 1} 行第 {hint['col'] + 1} 列", details["hint"])

        # Fix the wrong entry, then fill the rest: finished state.
        game2.advance(data, {"action": "set", "row": row, "col": col,
                             "value": data["solution"][row * data["size"] + col]}, None)
        fill_correct(game2, clock2, data)
        view = game2.public(data)
        details = game2.scene_details(view)
        self.assertEqual(details["status"], "finished")
        self.assertEqual(details["outcome"], "puzzle_win")
        self.assertTrue(details["new_best"])
        self.assertIn("完成", details["summary"])
        self.assertIn("刷新", details["summary"])
        self.assertIn("36/36", details["summary"])
        self.assertIn("还剩 0 格", details["summary"])
        self.assertEqual(details["empty"], 0)
        self.assertEqual(details["best_time"], details["elapsed"])
        self.assertEqual(details["hint"], "")
        self.assertIn("完成整盘", details["last_action"])
        self.assertGreaterEqual(details["mistakes"], 1)

        # Stopped state.
        game3, clock3 = make_game(3000.0)
        _, data = fresh_state("easy", clock=clock3)
        game3.concede(data)
        details = game3.scene_details(game3.public(data))
        self.assertEqual(details["status"], "stopped")
        self.assertEqual(details["outcome"], "stopped")
        self.assertIn("主动结束", details["summary"])
        self.assertIn("轻松", details["summary"])
        self.assertIn("4×4", details["summary"])
        self.assertFalse(details["new_best"])
        self.assertEqual(details["hint"], "")

    def test_scene_details_handles_partial_and_malformed_views(self):
        game, clock = make_game()
        for view in (None, "x", 3, [], [1], True, 3.5):
            self.assertIsNone(game.scene_details(view))
        for view in ({}, {"difficulty": "expert"}, {"difficulty": "nightmare"},
                     {"difficulty": "easy", "filled": "many", "elapsed": -4, "mistakes": True,
                      "attempts": "2", "best_time": "9", "best_times": [], "status": "weird",
                      "hint": "not a dict", "last_event": [], "clues": -1, "outcome": 7}):
            with self.subTest(view=repr(view)[:40]):
                details = game.scene_details(view)
                self.assertIsInstance(details, dict)
                self.assertIsInstance(details["summary"], str)
                self.assertTrue(details["summary"])
                self.assertIn(details["difficulty"], DIFFICULTY_ORDER)
                self.assertGreaterEqual(details["filled"], 0)
                self.assertLessEqual(details["filled"], details["total"])
                self.assertEqual(details["empty"], details["total"] - details["filled"])
                self.assertGreaterEqual(details["elapsed"], 0)
                self.assertGreaterEqual(details["attempts"], 0)
                self.assertGreaterEqual(details["mistakes"], 0)
                self.assertIn(details["status"], STATUSES + ("unknown",))
                json.dumps(details, ensure_ascii=False, allow_nan=False)
        # Out-of-range numbers are clamped, never echoed as facts.
        details = game.scene_details({"difficulty": "easy", "filled": 999, "clues": 0,
                                      "attempts": -5, "mistakes": -2, "elapsed": -9,
                                      "best_time": -1, "best_times": {"easy": -3}})
        self.assertEqual((details["filled"], details["empty"], details["size"], details["total"]), (16, 0, 4, 16))
        self.assertGreaterEqual(details["clues"], 1)
        self.assertEqual((details["attempts"], details["mistakes"], details["elapsed"]), (0, 0, 0))
        self.assertIsNone(details["best_time"])

    def test_scene_details_win_event_and_last_action(self):
        game, clock = make_game(4000.0)
        _, data = fresh_state("easy", clock=clock)
        row, col = first_empty(data)
        game.advance(data, {"action": "set", "row": row, "col": col,
                            "value": data["solution"][row * data["size"] + col]}, None)
        details = game.scene_details(game.public(data))
        self.assertEqual(details["last_action"], f"在第 {row + 1} 行第 {col + 1} 列填入 {data['board'][row * data['size'] + col]}")
        clock.advance(2.0)
        game.advance(data, {"action": "erase", "row": row, "col": col}, None)
        details = game.scene_details(game.public(data))
        self.assertEqual(details["last_action"], f"擦除第 {row + 1} 行第 {col + 1} 列")
        game.advance(data, {"action": "undo"}, None)
        details = game.scene_details(game.public(data))
        self.assertIn("撤销上一步", details["last_action"])
        fill_correct(game, clock, data)
        details = game.scene_details(game.public(data))
        self.assertIn("完成整盘", details["last_action"])
        self.assertEqual(details["progress"], "16/16")

    def test_scene_details_never_leaks_solution_values_beyond_hint(self):
        game, clock = make_game(5000.0)
        _, data = fresh_state("classic", clock=clock)
        details = game.scene_details(game.public(data))
        serialized = json.dumps(details, ensure_ascii=False)
        self.assertNotIn("solution", serialized)
        self.assertEqual(details["hint"], "")
        # No private fields are copied into the scene dict.
        for key in FORBIDDEN_PUBLIC_KEYS:
            self.assertNotIn(key, details)
        # A hint is allowed in facts, but only while it is actually displayed.
        game.hint(data)
        details = game.scene_details(game.public(data))
        hint = game.public(data)["hint"]
        self.assertIn(hint["text"], details["summary"])


# --------------------------------------------------------------------------- #
# 10. JSON round-trips and robustness
# --------------------------------------------------------------------------- #


class TestSerializationAndRobustness(unittest.TestCase):
    def test_private_state_round_trips_through_json_and_keeps_working(self):
        game, clock = make_game(1000.0)
        rng = RecordingRng(pick="first")
        data = game.start({}, rng)
        row, col, wrong = find_nonconflicting_wrong(data)
        game.advance(data, {"action": "set", "row": row, "col": col, "value": wrong}, None)
        game.hint(data)
        cloned = json.loads(json.dumps(data, ensure_ascii=False, allow_nan=False))
        self.assertEqual(cloned, data)
        # A JSON-round-tripped state must still be accepted by the rules (same shape
        # as a plugin save/load); JSON turns tuples into lists, so keep lists only.
        self.assertEqual(json.loads(json.dumps(game.public(cloned), ensure_ascii=False,
                                               allow_nan=False)), game.public(data))
        unlocked = copy.deepcopy(cloned)
        game.advance(unlocked, {"action": "reset"}, None)
        self.assertEqual(game.public(unlocked)["status"], "ready")
        self.assertEqual(game.public(unlocked)["board"], unlocked["puzzle"])
        self.assertTrue(_state_is_json(data))
        self.assertTrue(_state_is_json(unlocked))

    def test_public_view_is_json_serializable_in_every_stage(self):
        game, clock = make_game(2000.0)
        _, data = fresh_state("classic", best_times={"easy": 2, "classic": 3, "expert": 4}, clock=clock)
        stages = []
        stages.append(game.public(data))
        game.hint(data)
        stages.append(game.public(data))
        row, col, wrong = find_nonconflicting_wrong(data)
        game.advance(data, {"action": "set", "row": row, "col": col, "value": wrong}, None)
        stages.append(game.public(data))
        clock.advance(2.0)
        game.on_pause(data, clock.t)
        stages.append(game.public(data))
        game.on_resume(data, clock.t + 5.0)
        stages.append(game.public(data))
        game.advance(data, {"action": "erase", "row": row, "col": col}, None)
        stages.append(game.public(data))
        game.advance(data, {"action": "undo"}, None)
        stages.append(game.public(data))
        # The undo brought the wrong value back; fix it before completing.
        game.advance(data, {"action": "set", "row": row, "col": col,
                            "value": data["solution"][row * data["size"] + col]}, None)
        fill_correct(game, clock, data)
        stages.append(game.public(data))
        for index, view in enumerate(stages):
            with self.subTest(stage=index):
                self.assertTrue(FORBIDDEN_PUBLIC_KEYS.isdisjoint(view))
                encoded = json.dumps(view, ensure_ascii=False, allow_nan=False)
                decoded = json.loads(encoded)
                self.assertEqual(decoded, view)
                self.assertIsInstance(view["elapsed"], int)
                self.assertTrue(all(type(value) in (int, float) for value in [view["elapsed"]]))
                if view["started_at"] is not None:
                    self.assertFalse(isinstance(view["started_at"], bool))
                    self.assertTrue(math.isfinite(view["started_at"]))

    def test_advance_always_returns_a_turn_and_never_raises_on_hostile_input(self):
        game, clock = make_game(3000.0)
        _, data = fresh_state(clock=clock)
        before = copy.deepcopy(data)
        hostile = list(BAD_PAYLOADS) + [
            "\ud800", "{\"action\": \"set\"}", "\x00", "{\"action\":\"undo\",\"__proto__\":1}",
            {"__proto__": {"x": 1}}, {"constructor": "x"}, {"action": "set", "row": 0, "col": 0, "value": 1, "toString": 1},
            "{" * 500 + "}" * 500, "[" * 500 + "]" * 500,
        ]
        for payload in hostile:
            with self.subTest(payload=repr(payload)[:50]):
                try:
                    turn = game.advance(data, payload, None)
                except Exception as exc:  # pragma: no cover - failure path
                    self.fail(f"advance raised {type(exc).__name__}: {exc}")
                self.assertIsInstance(turn, Turn)
                self.assertFalse(turn.finished)
                self.assertTrue(turn.generated)
                self.assertEqual(data, before)
        # Valid moves after all that garbage still work.
        row, col = first_empty(data)
        turn = game.advance(data, {"action": "set", "row": row, "col": col,
                                   "value": data["solution"][row * data["size"] + col]}, None)
        self.assertIn("填入", turn.facts)
        self.assertEqual(data["status"], "playing")

    def test_private_state_contains_no_unserializable_values(self):
        for difficulty in DIFFICULTY_ORDER:
            game, clock = make_game()
            data = game._state_from_entry(PUZZLE_BANK[difficulty][0], None)
            for key, value in data.items():
                self.assertNotIsInstance(value, (set, frozenset, bytes, tuple))
            parsed = json.loads(json.dumps(data, ensure_ascii=False, allow_nan=False))
            self.assertEqual(parsed, data)
            # Board/puzzle/solution are flat int lists; given is a flat bool list.
            for key in ("puzzle", "solution", "board"):
                self.assertIsInstance(data[key], list)
                self.assertTrue(all(type(value) is int for value in data[key]))
            self.assertTrue(all(type(value) is bool for value in data["given"]))
            self.assertEqual(len(data["given"]), DIFFICULTIES[difficulty]["size"] ** 2)

    def test_aliases_and_resolution(self):
        self.assertEqual(resolve_difficulty("easy"), "easy")
        self.assertEqual(resolve_difficulty("classic"), "classic")
        self.assertEqual(resolve_difficulty("expert"), "expert")
        self.assertEqual(resolve_difficulty("Easy"), "classic")
        self.assertEqual(resolve_difficulty(" expert"), "classic")
        self.assertEqual(difficulty_name("expert"), "挑战")
        self.assertEqual(difficulty_name("bogus"), "经典")

    def test_historical_legacy_state_without_optional_fields_is_handled(self):
        # A save missing optional counters still gets through moves safely: this
        # game has no released legacy schema, so missing required fields fall back
        # to an explanatory Turn, while optional ones default to zero.
        game, clock = make_game(4000.0)
        _, data = fresh_state(clock=clock)
        minimal = {key: data[key] for key in (
            "difficulty", "size", "box_rows", "box_cols", "puzzle", "solution", "board", "given",
            "status", "history", "best_times",
        )}
        minimal.update({"outcome": "", "attempts": 0, "mistakes": 0, "event_seq": 0,
                        "hint_count": 0, "started_at": None, "ended_at": None, "paused_at": None})
        row, col = first_empty(minimal)
        turn = game.advance(minimal, {"action": "set", "row": row, "col": col,
                                      "value": minimal["solution"][row * minimal["size"] + col]}, None)
        self.assertIn("填入", turn.facts)
        view = game.public(minimal)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["filled"], view["clues"] + 1)
        self.assertEqual(len(view["board"]), minimal["size"] ** 2)


# --------------------------------------------------------------------------- #
# 11. Audit regressions (task-40): huge timestamps, hint ranges, stop state
# --------------------------------------------------------------------------- #


class TestAuditRegressions(unittest.TestCase):
    """Regressions from the task-35 audit: corrupt saves and stopped-round state."""

    def _playing_state(self, difficulty="classic", start=1000.0):
        game, clock = make_game(start)
        _, data = fresh_state(difficulty, clock=clock)
        row, col = first_empty(data)
        game.advance(data, {"action": "set", "row": row, "col": col,
                            "value": data["solution"][row * data["size"] + col]}, None)
        self.assertEqual(data["status"], "playing")
        return game, clock, data

    def test_is_timestamp_accepts_huge_ints_and_rejects_non_numbers(self):
        huge = 10 ** 400
        for value in (huge, -huge, 10 ** 309, 10 ** 30, -(10 ** 30), 0, 1, -7, 1000.0, -2.5):
            with self.subTest(value=str(value)[:16]):
                self.assertTrue(_is_timestamp(value))
        for value in (True, False, None, "1000", "now", b"1", [], (1,), {}, object(),
                      float("nan"), float("inf"), -float("inf")):
            with self.subTest(value=repr(value)[:24]):
                self.assertFalse(_is_timestamp(value))
        # math.isfinite(10**400) raises OverflowError — _is_timestamp must not.
        with self.assertRaises(OverflowError):
            math.isfinite(huge)
        self.assertTrue(_is_timestamp(huge))

    def test_span_tolerates_huge_ints_and_mixed_float_arithmetic(self):
        huge = 10 ** 400
        self.assertEqual(_span(huge, 1000.0), 0)
        self.assertEqual(_span(1000.0, huge), 0)
        self.assertEqual(_span(huge, huge - 5), 5)
        self.assertEqual(_span(huge + 5, huge), 5)
        self.assertEqual(_span(huge, 10 ** 399), huge - 10 ** 399)
        self.assertEqual(_span(1000.5, 1000.0), 0.5)
        self.assertEqual(_span(1000.0, 1000.0), 0)
        self.assertEqual(_span(1000.0, 2000.0), 0)
        self.assertEqual(_span(-huge, huge), 0)  # int - int is exact even when huge
        self.assertEqual(_span(None, 1000.0), 0)
        self.assertEqual(_span(1000.0, None), 0)
        self.assertEqual(_span(float("nan"), 1000.0), 0)

    def test_huge_timestamps_never_crash_public_hint_advance_or_concede(self):
        """A corrupt save holding 10**400 in any timestamp field must stay usable.

        Before the audit fix, ``math.isfinite(10**400)`` raised OverflowError
        inside ``_is_timestamp`` and blew up public/advance/hint/concede.
        """
        game, clock, base = self._playing_state("classic", 1000.0)
        huge = 10 ** 400
        values = (huge, -huge, 10 ** 309, 10 ** 30, -(10 ** 30))
        size = base["size"]
        empty = next(i for i, value in enumerate(base["board"]) if value == 0)
        erow, ecol = divmod(empty, size)
        evalue = base["solution"][empty]
        filled_index = next(i for i, value in enumerate(base["board"])
                            if value and not base["given"][i])
        frow, fcol = divmod(filled_index, size)
        for key in ("started_at", "ended_at", "paused_at"):
            for value in values:
                with self.subTest(key=key, value=str(value)[:14]):
                    data = copy.deepcopy(base)
                    data[key] = value
                    # The huge int is still a valid timestamp/state; nothing raises.
                    self.assertTrue(_state_ok(data))
                    self.assertTrue(_state_is_json(data))
                    view = game.public(data)
                    self.assertEqual(set(view), PUBLIC_KEYS)
                    self.assertTrue(FORBIDDEN_PUBLIC_KEYS.isdisjoint(view))
                    self.assertIsInstance(view["elapsed"], int)
                    self.assertGreaterEqual(view["elapsed"], 0)
                    json.dumps(view, ensure_ascii=False, allow_nan=False)
                    details = game.scene_details(view)
                    self.assertEqual(details["status"], "playing")
                    self.assertIsInstance(details["summary"], str)
                    self.assertIsInstance(details["elapsed"], int)
                    self.assertGreaterEqual(details["elapsed"], 0)
                    self.assertIsInstance(game.opening(data), Turn)
                    self.assertIsInstance(game.instructions(data), str)
                    self.assertIsInstance(game.describe_action(data, {"action": "undo"}), str)
                    # hint() reads the timestamps through _state_ok and _elapsed only.
                    hinted = copy.deepcopy(data)
                    self.assertIsInstance(game.hint(hinted), Turn)
                    hint_view = game.public(hinted)
                    self.assertIsInstance(hint_view["hint"], dict)
                    self.assertEqual(hint_view["hint"]["value"],
                                     hinted["solution"][hint_view["hint"]["row"] * size +
                                                        hint_view["hint"]["col"]])
                    json.dumps(hint_view, ensure_ascii=False, allow_nan=False)
                    # A legal set on a different empty cell still works.
                    moved = copy.deepcopy(data)
                    turn = game.advance(moved, {"action": "set", "row": erow, "col": ecol,
                                                "value": evalue}, None)
                    self.assertIsInstance(turn, Turn)
                    self.assertFalse(turn.finished)
                    self.assertEqual(moved["board"][empty], evalue)
                    json.dumps(game.public(moved), ensure_ascii=False, allow_nan=False)
                    # undo / erase still apply.
                    undone = copy.deepcopy(data)
                    self.assertIsInstance(game.advance(undone, {"action": "undo"}, None), Turn)
                    self.assertEqual(undone["board"][filled_index], 0)
                    erased = copy.deepcopy(data)
                    self.assertIsInstance(game.advance(erased, {"action": "erase", "row": frow,
                                                                "col": fcol}, None), Turn)
                    self.assertEqual(erased["board"][filled_index], 0)
                    # concede stops the round and public/scene stay consistent.
                    stopped = copy.deepcopy(data)
                    turn = game.concede(stopped)
                    self.assertTrue(turn.finished)
                    self.assertEqual(turn.outcome, "stopped")
                    stopped_view = game.public(stopped)
                    self.assertEqual(stopped_view["status"], "stopped")
                    self.assertEqual(stopped_view["outcome"], "stopped")
                    self.assertIsNone(stopped_view["hint"])
                    stopped_scene = game.scene_details(stopped_view)
                    self.assertEqual(stopped_scene["status"], "stopped")
                    self.assertEqual(stopped_scene["outcome"], "stopped")
                    self.assertIn("主动结束", stopped_scene["summary"])
                    json.dumps(stopped_view, ensure_ascii=False, allow_nan=False)
                    json.dumps(stopped_scene, ensure_ascii=False, allow_nan=False)

    def test_huge_timestamps_in_pause_hooks_do_not_overflow(self):
        game, clock, base = self._playing_state("classic", 1000.0)
        huge = 10 ** 400
        # A huge pause marker is stored verbatim; elapsed stays a safe integer.
        data = copy.deepcopy(base)
        game.on_pause(data, huge)
        self.assertEqual(data["paused_at"], huge)
        self.assertEqual(game.public(data)["elapsed"], 0)
        # Resuming with a matching huge clock excludes the paused span exactly.
        game.on_resume(data, huge + 50)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1050.0)
        self.assertEqual(game.public(data)["elapsed"], 0)

        # A normal pause resumed at a huge clock must not raise from float(int).
        data = copy.deepcopy(base)
        game.on_pause(data, 1012.4)
        self.assertEqual(data["paused_at"], 1012.4)
        game.on_resume(data, huge)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1000.0)

        # A huge started_at makes a normal pause "before the round" → ignored.
        data = copy.deepcopy(base)
        data["started_at"] = huge
        game.on_pause(data, 1005.0)
        self.assertIsNone(data["paused_at"])
        game.on_resume(data, 1006.0)
        self.assertEqual(data["started_at"], huge)

        # Huge paused_at with a normal resume clock: incompatible span is 0.
        data = copy.deepcopy(base)
        data["paused_at"] = huge
        game.on_resume(data, 1005.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1000.0)

        # Huge `now` passed to pause when the timer is already running is accepted;
        # viewing the state afterwards must still not raise.
        data = copy.deepcopy(base)
        game.on_pause(data, huge)
        view = game.public(data)
        self.assertIsInstance(view["elapsed"], int)
        self.assertGreaterEqual(view["elapsed"], 0)
        json.dumps(view, ensure_ascii=False, allow_nan=False)

        # Terminal rounds ignore pause/resume regardless of the timestamp size.
        stopped = copy.deepcopy(base)
        game.concede(stopped)
        before = copy.deepcopy(stopped)
        game.on_pause(stopped, huge)
        game.on_resume(stopped, huge)
        self.assertEqual(stopped, before)

    def test_hint_view_drops_out_of_range_mismatched_and_malformed_hints(self):
        game, clock = make_game(1000.0)
        _, data = fresh_state("classic", clock=clock)
        size = data["size"]
        empty = next(i for i, value in enumerate(data["board"]) if value == 0)
        erow, ecol = divmod(empty, size)
        correct = data["solution"][empty]
        wrong_digit = 1 if correct != 1 else 2
        bad_hints = [
            {"row": 99, "col": 99, "value": 99, "text": "伪造的提示"},
            {"row": size, "col": 0, "value": 1, "text": "x"},
            {"row": 0, "col": size, "value": 1, "text": "x"},
            {"row": -1, "col": 0, "value": 1, "text": "x"},
            {"row": 0, "col": -1, "value": 1, "text": "x"},
            {"row": 0, "col": 0, "value": 0, "text": "x"},
            {"row": 0, "col": 0, "value": size + 1, "text": "x"},
            {"row": 0, "col": 0, "value": -1, "text": "x"},
            {"row": 99, "col": 0, "value": 99, "text": "x"},
            {"row": True, "col": 0, "value": 1, "text": "x"},
            {"row": 0, "col": False, "value": 1, "text": "x"},
            {"row": 0, "col": 0, "value": True, "text": "x"},
            {"row": 0.0, "col": 0, "value": 1, "text": "x"},
            {"row": 0, "col": 0, "value": "1", "text": "x"},
            {"row": [0], "col": 0, "value": 1, "text": "x"},
            {"row": 0, "col": 0, "value": 1, "text": 123},
            {"row": 0, "col": 0, "value": 1, "text": None},
            {"row": 0, "col": 0, "value": 1},
            # In range, but not the answer for that cell → still not a valid hint.
            {"row": erow, "col": ecol, "value": wrong_digit, "text": "伪造的提示"},
        ]
        for hint in bad_hints:
            with self.subTest(hint=repr(hint)[:64]):
                corrupt = copy.deepcopy(data)
                corrupt["hint"] = hint
                before = copy.deepcopy(corrupt)
                view = game.public(corrupt)
                self.assertIsNone(view["hint"], "a corrupt hint must never reach the public view")
                self.assertEqual(corrupt, before, "public() must not mutate the private state")
                self.assertEqual(game.scene_details(view)["hint"], "")
                json.dumps(view, ensure_ascii=False, allow_nan=False)
        for hint in (None, "x", 5, [], ["row", 0, 0, 1], {"row": 0}):
            corrupt = copy.deepcopy(data)
            corrupt["hint"] = hint
            self.assertIsNone(game.public(corrupt)["hint"])
        # A well-formed in-range hint that matches the solution still passes, with
        # only the four allowlisted fields copied.
        good = copy.deepcopy(data)
        good["hint"] = {"row": erow, "col": ecol, "value": correct, "text": "第 1 行第 1 列可以填 X。",
                        "extra": 1}
        view = game.public(good)
        self.assertEqual(set(view["hint"]), {"row", "col", "value", "text"})
        self.assertEqual((view["hint"]["row"], view["hint"]["col"], view["hint"]["value"]),
                         (erow, ecol, correct))
        # A real hint produced by the game passes the same validation.
        game.hint(data)
        real = game.public(data)["hint"]
        self.assertIsInstance(real, dict)
        self.assertEqual(real["value"], data["solution"][real["row"] * size + real["col"]])
        self.assertEqual(data["board"][real["row"] * size + real["col"]], 0)
        # Direct helper level: ranges are enforced, text is kept, extras dropped.
        self.assertIsNone(_hint_view({"row": 99, "col": 99, "value": 99, "text": "x"}, size))
        self.assertIsNone(_hint_view({"row": 0, "col": 0, "value": 1, "text": "x"}, 0))
        self.assertEqual(_hint_view({"row": 0, "col": 1, "value": 2, "text": "ok"}, size),
                         {"row": 0, "col": 1, "value": 2, "text": "ok"})
        # With a reference grid, a wrong in-range digit is rejected as well.
        self.assertIsNone(_hint_view({"row": 0, "col": 1, "value": 2, "text": "ok"}, size,
                                     [0] * (size * size)))
        # A corrupt hint event must not leak through last_event when the hint
        # object itself is rejected (or the two disagree).
        for event_hint in (
            {"row": 99, "col": 99, "value": 99, "text": "x"},
            {"row": erow, "col": ecol, "value": wrong_digit, "text": "x"},
        ):
            corrupt = copy.deepcopy(data)
            corrupt["hint"] = event_hint
            corrupt["last_event"] = {"seq": 7, "type": "hint", "row": event_hint["row"],
                                     "col": event_hint["col"], "value": event_hint["value"]}
            corrupt["event_seq"] = 7
            view = game.public(corrupt)
            self.assertIsNone(view["hint"])
            self.assertEqual(view["last_event"], {"seq": 7, "type": "start"})
            self.assertNotIn("value", view["last_event"])
            json.dumps(view, ensure_ascii=False, allow_nan=False)
        # A valid hint object with a disagreeing last_event hint is still shown
        # as a hint, but the event is neutralised.
        corrupt = copy.deepcopy(data)
        corrupt["hint"] = {"row": erow, "col": ecol, "value": correct, "text": "ok"}
        corrupt["last_event"] = {"seq": 8, "type": "hint", "row": 0, "col": 0, "value": size}
        corrupt["event_seq"] = 8
        view = game.public(corrupt)
        self.assertEqual(view["hint"]["value"], correct)
        self.assertEqual(view["last_event"], {"seq": 8, "type": "start"})
        # A consistent valid hint + hint event passes through unchanged.
        corrupt = copy.deepcopy(data)
        corrupt["hint"] = {"row": erow, "col": ecol, "value": correct, "text": "ok"}
        corrupt["last_event"] = {"seq": 9, "type": "hint", "row": erow, "col": ecol,
                                 "value": correct}
        corrupt["event_seq"] = 9
        view = game.public(corrupt)
        self.assertEqual(view["hint"]["value"], correct)
        self.assertEqual(view["last_event"], {"seq": 9, "type": "hint", "row": erow,
                                              "col": ecol, "value": correct})

    def test_concede_public_status_and_scene_details_agree(self):
        best = {"easy": 4, "classic": 25, "expert": 90}
        # Ready round: no timer, nothing written, scene describes an actively ended round.
        game, clock = make_game(1000.0)
        _, ready = fresh_state("classic", best_times=best, clock=clock)
        turn = game.concede(ready)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "stopped")
        self.assertIn("收在这里", turn.facts)
        view = game.public(ready)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertTrue(view["finished"])
        self.assertFalse(view["completed"])
        self.assertEqual(view["best_times"], best)
        self.assertEqual(view["best_time"], 25)
        self.assertFalse(view["new_best"])
        self.assertFalse(view["undo_available"])
        self.assertIsNone(view["hint"])
        self.assertEqual(view["last_event"], {"seq": 1, "type": "stopped"})
        scene = game.scene_details(view)
        self.assertEqual(scene["status"], "stopped")
        self.assertEqual(scene["outcome"], "stopped")
        self.assertEqual((scene["difficulty"], scene["difficulty_name"], scene["size"]),
                         ("classic", "经典", 6))
        self.assertEqual((scene["filled"], scene["empty"], scene["total"]), (16, 20, 36))
        self.assertEqual(scene["progress"], "16/36")
        self.assertEqual(scene["elapsed"], 0)
        self.assertEqual((scene["attempts"], scene["mistakes"]), (0, 0))
        self.assertEqual(scene["best_time"], 25)
        self.assertFalse(scene["new_best"])
        self.assertEqual(scene["hint"], "")
        self.assertEqual(scene["last_action"], "主动结束了本局")
        self.assertIn("主动结束", scene["summary"])
        self.assertIn("已填 16/36 格", scene["summary"])
        self.assertIn("还剩 20 格", scene["summary"])
        self.assertIn("未揭晓答案", scene["summary"])
        for key in FORBIDDEN_PUBLIC_KEYS:
            self.assertNotIn(key, scene)
        self.assertNotIn("solution", json.dumps(scene, ensure_ascii=False))
        json.dumps(view, ensure_ascii=False, allow_nan=False)
        json.dumps(scene, ensure_ascii=False, allow_nan=False)

        # Playing round with a wrong entry, a hint and a paused span: concede freezes
        # the clock, clears the hint, writes no record and both projections agree.
        game2, clock2 = make_game(2000.0)
        _, playing = fresh_state("classic", best_times=best, clock=clock2)
        row, col, wrong = find_nonconflicting_wrong(playing)
        game2.advance(playing, {"action": "set", "row": row, "col": col, "value": wrong}, None)
        clock2.advance(4.2)
        game2.hint(playing)
        self.assertIsNotNone(playing["hint"])
        turn = game2.concede(playing)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        view = game2.public(playing)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertTrue(view["finished"])
        self.assertFalse(view["completed"])
        self.assertEqual(view["elapsed"], 4)
        self.assertEqual((view["attempts"], view["mistakes"]), (1, 1))
        self.assertEqual(view["filled"], 17)
        self.assertEqual(view["empty"], 19)
        self.assertEqual(view["wrong"], [row * 6 + col])
        self.assertIsNone(view["hint"])
        self.assertEqual(view["best_times"], best)
        self.assertEqual(view["best_time"], 25)
        self.assertFalse(view["new_best"])
        self.assertEqual(view["last_event"]["type"], "stopped")
        self.assertFalse(view["undo_available"])
        scene = game2.scene_details(view)
        self.assertEqual(scene["status"], "stopped")
        self.assertEqual(scene["outcome"], "stopped")
        self.assertEqual(scene["elapsed"], 4)
        self.assertEqual((scene["filled"], scene["empty"]), (17, 19))
        self.assertEqual(scene["progress"], "17/36")
        self.assertEqual((scene["attempts"], scene["mistakes"]), (1, 1))
        self.assertEqual(scene["best_time"], 25)
        self.assertFalse(scene["new_best"])
        self.assertEqual(scene["hint"], "")
        self.assertEqual(scene["last_action"], "主动结束了本局")
        self.assertIn("主动结束", scene["summary"])
        self.assertIn("已填 17/36 格", scene["summary"])
        self.assertIn("还剩 19 格", scene["summary"])
        self.assertIn("失误 1 次", scene["summary"])
        self.assertIn("未揭晓答案", scene["summary"])
        self.assertNotIn("solution", json.dumps(scene, ensure_ascii=False))
        json.dumps(scene, ensure_ascii=False, allow_nan=False)

        # Concede while paused: elapsed stays frozen at the pause point in both.
        game3, clock3 = make_game(3000.0)
        _, paused = fresh_state("easy", clock=clock3)
        r3, c3 = first_empty(paused)
        game3.advance(paused, {"action": "set", "row": r3, "col": c3,
                               "value": paused["solution"][r3 * paused["size"] + c3]}, None)
        clock3.advance(2.0)
        game3.on_pause(paused, 3002.0)
        clock3.advance(60.0)
        game3.concede(paused)
        view = game3.public(paused)
        scene = game3.scene_details(view)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["elapsed"], 2)
        self.assertEqual(scene["status"], "stopped")
        self.assertEqual(scene["elapsed"], 2)
        self.assertIn("主动结束", scene["summary"])
        self.assertIsNone(paused["paused_at"])

    def test_shared_settle_stopped_room_uses_concede(self):
        """The shared stop/expire helper calls Game.concede; status must become stopped."""
        try:
            from astrbot_plugin_play_together.state import _settle_stopped_room
        except (ImportError, AttributeError) as error:  # pragma: no cover - helper is shared
            self.skipTest(f"shared settle helper unavailable: {error}")
        game, clock = make_game(3000.0)
        _, data = fresh_state("classic", best_times={"easy": None, "classic": 31, "expert": None},
                              clock=clock)
        row, col, wrong = find_nonconflicting_wrong(data)
        game.advance(data, {"action": "set", "row": row, "col": col, "value": wrong}, None)
        clock.advance(3.0)
        room = types.SimpleNamespace(game="sudoku", data=data)
        _settle_stopped_room(room, {"sudoku": game})
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["outcome"], "stopped")
        self.assertEqual(data["last_event"]["type"], "stopped")
        view = game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertTrue(view["finished"])
        self.assertFalse(view["completed"])
        self.assertEqual(view["elapsed"], 3)
        self.assertIsNone(view["hint"])
        self.assertFalse(view["undo_available"])
        details = game.scene_details(view)
        self.assertEqual(details["status"], "stopped")
        self.assertEqual(details["outcome"], "stopped")
        self.assertIn("主动结束", details["summary"])
        self.assertIn("已填 17/36 格", details["summary"])
        self.assertEqual(details["elapsed"], 3)
        self.assertEqual(details["best_time"], 31)
        self.assertFalse(details["new_best"])
        self.assertEqual(game.public(data)["best_times"],
                         {"easy": None, "classic": 31, "expert": None})
        # A retried settle (shared code may call it more than once) is a safe no-op.
        before = copy.deepcopy(data)
        _settle_stopped_room(room, {"sudoku": game})
        self.assertEqual(data, before)
        self.assertEqual(game.scene_details(game.public(data)), details)


if __name__ == "__main__":
    unittest.main()
