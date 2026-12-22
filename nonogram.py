"""Server-side rules for 数织 / Nonogram (a.k.a. Picross, 像素画, 逻辑画).

The browser only ever sees :meth:`NonogramGame.public`.  Every round is one
curated pixel picture from a small, pre-verified bank::

    easy     轻松   5×5    6 pictures (heart, tree, house, star, flower, boat)
    classic  经典  10×10   8 pictures (cat, mushroom, sailboat, rocket, coffee,
                                        umbrella, music note, crown)

Every picture is a hand-drawn bitmap whose row/column run clues have **exactly
one** solution (see :func:`validate_bank` and ``count_solutions``).  A round
starts from an empty board with a fresh copy of the clues.  The private state
also holds the solution, which never reaches ``public`` while the round is
still being played.  Completing a round turns the remaining empty cells into
crosses so the finished view (and anybody watching the finished table) can
admire the whole picture.

Rules
-----
Each clue number is the length of one run of filled cells in that row/column,
in order, with at least one blank cell between consecutive runs.  A cell is
``0`` (blank / unmarked), ``1`` (filled) or ``2`` (crossed out).  A round is
solved once every cell that belongs to the picture is filled and no cell that
does not belong to it is filled; crosses are an optional (yet very useful)
notebook and do not have to cover every blank cell.  On victory the view
shows the complete picture, with blanks rendered as crosses.

Web payloads are small JSON objects with a strict allowlist::

    {"action": "fill",  "row": 3, "col": 4}   # paint (toggle off if already filled)
    {"action": "cross", "row": 3, "col": 4}   # mark × (toggle off if already crossed)
    {"action": "clear", "row": 3, "col": 4}   # always erase the cell
    {"action": "undo"}                        # undo the last edit or hint
    {"action": "reset"}                       # clear the same picture and its clock
    {"action": "level", "value": "easy" | "classic"}
    {"action": "hint"}                        # same as calling hint(data)

``fill`` / ``cross`` toggle the cell off when it already carries that mark and
overwrite the other mark otherwise; ``clear`` is the unambiguous eraser.  An
edit always records ``before``/``after``/``source`` in a bounded undo history
(``MAX_HISTORY`` entries).  The very first accepted edit -- a paint, a cross, a
clear of an existing mark, or a hint -- starts the clock (``started_at`` from
the injected clock) and locks the current difficulty.  ``undo`` restores the
cell and steps the move counter back, but never rewinds the clock and never
re-unlocks the difficulty; undoing a hint restores the cell too while
``hints_used`` stays honest.  ``reset`` clears cells, history, counters and
the clock while keeping the same picture and every best time; it returns the
round to ``ready`` so the difficulty can be chosen again.  ``level`` is only
allowed while the round is ready with no accepted edit: picking the other tier
deals a picture from that tier, picking the current tier deals a *different*
picture of the same tier, and both preserve every best time.  Once a round
has ended, undo/reset/level/hint/edit are all refused without touching state.

Timing and records
------------------
The game overrides :meth:`Game.on_pause` / :meth:`Game.on_resume` the same way
Hanoi and Sudoku do: pausing a started round stores ``paused_at`` so
``elapsed`` freezes; resuming shifts ``started_at`` forward by exactly the
paused span.  Repeated, stale, out-of-order or malformed notifications are
tolerated.  Only a win can write a record: the fastest run per tier is kept as
whole seconds (``MIN_BEST_TIME``..``MAX_BEST_TIME``) in ``best_times`` and as
the scalar ``best_time`` of the current tier; ``new_best_time`` is true only on
the winning view that actually beat (or set) the record.  ``concede`` marks the
round ``stopped`` and writes no record.

Hints
-----
``hint(data)`` (and the equivalent ``{"action": "hint"}`` payload) reveals
exactly one cell that is not yet marked correctly: a needed cell is painted,
a cell that must stay blank gets a cross.  The pool is walked in row-major
order starting at ``hints_used`` so repeated hints reveal different cells.
A hint is a real, undoable move: it starts the clock if needed, counts in
``moves``, increments ``hints_used``, never touches the best records and can
finish the picture.  When no incorrect cell remains there is nothing to hint.

The module depends only on ``game_api``; it never imports the registry,
framework or state modules.
"""

import json
import math
import time
from functools import lru_cache

from .game_api import PUZZLE_GAMES, Game, Turn

NONOGRAM_KEYS = ("nonogram",)

DIFFICULTIES = {
    "easy": {"id": "easy", "name": "轻松", "size": 5, "tagline": "5×5 · 一眼能望到底"},
    "classic": {"id": "classic", "name": "经典", "size": 10, "tagline": "10×10 · 慢慢描成画"},
}
DIFFICULTY_ORDER = ("easy", "classic")
DIFFICULTY_IDS = DIFFICULTY_ORDER
DEFAULT_DIFFICULTY = "classic"

STATUSES = ("ready", "playing", "finished", "stopped")
TERMINAL_STATUSES = ("finished", "stopped")
EVENT_TYPES = (
    "start", "fill", "cross", "clear", "undo", "reset", "level", "hint", "win", "stopped",
)
OUTCOMES = ("puzzle_win", "stopped")

CELL_EMPTY = 0
CELL_FILLED = 1
CELL_CROSSED = 2
CELL_VALUES = (CELL_EMPTY, CELL_FILLED, CELL_CROSSED)

MODE_FILL = "fill"
MODE_CROSS = "cross"
MODES = (MODE_FILL, MODE_CROSS)

ACTION_FILL = "fill"
ACTION_CROSS = "cross"
ACTION_CLEAR = "clear"
ACTION_UNDO = "undo"
ACTION_RESET = "reset"
ACTION_LEVEL = "level"
ACTION_HINT = "hint"
ACTIONS = (
    ACTION_FILL, ACTION_CROSS, ACTION_CLEAR, ACTION_UNDO, ACTION_RESET, ACTION_LEVEL, ACTION_HINT,
)
CELL_ACTIONS = (ACTION_FILL, ACTION_CROSS, ACTION_CLEAR)
EDIT_SOURCES = (ACTION_FILL, ACTION_CROSS, ACTION_CLEAR, ACTION_HINT)

CELL_KEYS = frozenset(("action", "row", "col"))
SIMPLE_KEYS = frozenset(("action",))
LEVEL_KEYS = frozenset(("action", "value"))

MAX_HISTORY = 300
MAX_PAYLOAD = 400
MIN_BEST_TIME = 1
MAX_BEST_TIME = 24 * 60 * 60
MAX_SOLVER_SIZE = 12

PUBLIC_KEYS = frozenset((
    "game_name", "puzzle_id", "puzzle_index", "puzzle_count", "title", "subtitle",
    "difficulty", "difficulty_name", "size", "difficulties", "clues", "cells",
    "status", "finished", "outcome", "next", "moves", "hints_used", "elapsed",
    "started_at", "started", "best_time", "best_times", "new_best_time", "new_best",
    "undo_available", "hint_available", "last_event", "progress",
    "filled", "marked", "crossed", "total", "fill_target",
    "rows_done", "cols_done", "completed_rows", "completed_cols",
))
DIFFICULTY_PUBLIC_KEYS = frozenset(("id", "name", "size", "best_time", "count", "tagline"))
PROGRESS_PUBLIC_KEYS = frozenset((
    "marked", "filled", "crossed", "total", "fill_target", "percent",
    "rows_done", "cols_done", "completed_rows", "completed_cols",
))
PRIVATE_KEYS = frozenset((
    "solution", "history", "hint_count", "hints_total", "event_seq", "paused_at",
    "ended_at", "started_at_private", "rng", "random", "seed", "solver", "answers",
))

_INVALID_COMMAND_TEXT = (
    "没认出这一步操作。点格子会按当前模式填色或标 ×；也可以提交 "
    "{\"action\":\"fill|cross|clear\",\"row\":0,\"col\":0}、{\"action\":\"undo\"}、"
    "{\"action\":\"reset\"}、{\"action\":\"level\",\"value\":\"easy|classic\"} 或 "
    "{\"action\":\"hint\"}。这一步没有生效。"
)
_BROKEN_STATE_TEXT = "这一局数织的数据不完整，点“再来一局”重新发一幅图吧。"


# --------------------------------------------------------------------------- text helpers
def _now():
    return time.time()


def format_time(seconds):
    """Format whole seconds as ``MM:SS`` (or ``H:MM:SS`` past an hour)."""
    total = max(0, int(seconds)) if not isinstance(seconds, bool) and isinstance(seconds, (int, float)) else 0
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def duration_text(seconds):
    """Human Chinese duration, e.g. ``2 分 05 秒`` / ``45 秒``."""
    total = max(0, int(seconds)) if not isinstance(seconds, bool) and isinstance(seconds, (int, float)) else 0
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} 小时 {minutes} 分 {secs} 秒"
    if minutes:
        return f"{minutes} 分 {secs:02d} 秒"
    return f"{secs} 秒"


def difficulty_name(difficulty=DEFAULT_DIFFICULTY):
    """Display name of a tier, falling back to the default tier."""
    spec = DIFFICULTIES.get(difficulty) if isinstance(difficulty, str) else None
    return spec["name"] if spec else DIFFICULTIES[DEFAULT_DIFFICULTY]["name"]


def resolve_difficulty(value):
    """Return a known tier id; missing or unknown values mean classic."""
    return value if type(value) is str and value in DIFFICULTIES else DEFAULT_DIFFICULTY


def size_for(difficulty=DEFAULT_DIFFICULTY):
    return DIFFICULTIES[resolve_difficulty(difficulty)]["size"]


# --------------------------------------------------------------------------- numeric helpers
def _number(value):
    """Finite float for a non-boolean int/float, else ``None`` (never raises)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _is_timestamp(value):
    return _number(value) is not None


def _valid_best_time(value):
    """A recorded best time is a plain (non-bool) integer in range."""
    return type(value) is int and MIN_BEST_TIME <= value <= MAX_BEST_TIME


def _nonneg(value, default=0):
    """A plain non-negative integer or *default*."""
    return value if type(value) is int and value >= 0 else default


def _int_in(value, low, high, default=0):
    return value if type(value) is int and low <= value <= high else default


# --------------------------------------------------------------------------- clue helpers
def line_clue(line):
    """Run-length clue of one binary line; an empty line is ``(0,)``."""
    runs = []
    current = 0
    for value in line:
        if value:
            current += 1
        elif current:
            runs.append(current)
            current = 0
    if current:
        runs.append(current)
    return tuple(runs) if runs else (0,)


def clue_total(clue):
    """Number of filled cells a clue describes (``(0,)`` -> 0)."""
    return sum(part for part in clue if type(part) is int and part > 0)


def clue_text(clue):
    """Render one clue for prose: ``2 1`` or ``0``."""
    return " ".join(str(part) for part in clue) if clue else "0"


def _clue_valid(clue, size):
    """Is *clue* a syntactically possible clue for a line of *size* cells?"""
    if type(size) is not int or size < 1:
        return False
    if not isinstance(clue, (list, tuple)) or not clue:
        return False
    parts = list(clue)
    if len(parts) == 1 and parts[0] == 0:
        return True
    if any(type(part) is not int or part < 1 for part in parts):
        return False
    return sum(parts) + len(parts) - 1 <= size


@lru_cache(maxsize=None)
def _patterns(parts, size):
    """All binary lines of *size* cells matching the non-empty *parts* clue."""
    out = []

    def walk(position, index, acc):
        if index == len(parts):
            out.append(tuple(acc + [0] * (size - position)))
            return
        run = parts[index]
        remaining = sum(parts[index + 1:]) + max(0, len(parts) - index - 1)
        last_start = size - run - remaining
        for start in range(position, last_start + 1):
            prefix = acc + [0] * (start - position) + [1] * run
            if index + 1 < len(parts):
                walk(start + run + 1, index + 1, prefix + [0])
            else:
                walk(start + run, index + 1, prefix)

    walk(0, 0, [])
    return tuple(out)


def line_patterns(clue, size):
    """Every binary line matching *clue*; ``()`` for an invalid clue or size."""
    if type(size) is not int or not 1 <= size <= MAX_SOLVER_SIZE:
        return ()
    if not isinstance(clue, (list, tuple)) or not clue:
        return ()
    parts = []
    for value in clue:
        if value == 0:
            continue
        if type(value) is not int or value < 0:
            return ()
        parts.append(value)
    if sum(parts) + max(0, len(parts) - 1) > size:
        return ()
    return _patterns(tuple(parts), size)


# --------------------------------------------------------------------------- solver (uniqueness helper)
def solve_clues(row_clues, col_clues, size, limit=2):
    """Return up to *limit* solutions for a row/column clue set.

    Line-wise constraint propagation (each row/column keeps only the patterns
    still compatible with the cells known so far) is followed by a small
    backtracking search on an unknown cell.  The result is a list of
    ``size × size`` tuples of ``0``/``1``.  Invalid clues or sizes simply yield
    an empty list; the helper never raises on hostile input.

    The solver is only a validation / test helper -- normal play, hints and
    scoring never call it.
    """
    if type(size) is not int or not 1 <= size <= MAX_SOLVER_SIZE:
        return []
    if type(limit) is not int or limit < 1:
        limit = 1
    limit = min(limit, 64)
    if not isinstance(row_clues, (list, tuple)) or not isinstance(col_clues, (list, tuple)):
        return []
    if len(row_clues) != size or len(col_clues) != size:
        return []
    if any(not _clue_valid(clue, size) for clue in row_clues):
        return []
    if any(not _clue_valid(clue, size) for clue in col_clues):
        return []
    row_candidates = [list(line_patterns(tuple(clue), size)) for clue in row_clues]
    col_candidates = [list(line_patterns(tuple(clue), size)) for clue in col_clues]
    if any(not candidates for candidates in row_candidates + col_candidates):
        return []
    solutions = []

    def propagate(cells):
        changed = True
        while changed:
            changed = False
            for row in range(size):
                allowed = [pattern for pattern in row_candidates[row]
                           if all(cells[row][col] is None or cells[row][col] == pattern[col]
                                  for col in range(size))]
                if not allowed:
                    return False
                for col in range(size):
                    values = {pattern[col] for pattern in allowed}
                    if len(values) == 1 and cells[row][col] is None:
                        cells[row][col] = values.pop()
                        changed = True
            for col in range(size):
                allowed = [pattern for pattern in col_candidates[col]
                           if all(cells[row][col] is None or cells[row][col] == pattern[row]
                                  for row in range(size))]
                if not allowed:
                    return False
                for row in range(size):
                    values = {pattern[row] for pattern in allowed}
                    if len(values) == 1 and cells[row][col] is None:
                        cells[row][col] = values.pop()
                        changed = True
        return True

    def search(cells):
        if len(solutions) >= limit:
            return
        if not propagate(cells):
            return
        choice = None
        for row in range(size):
            for col in range(size):
                if cells[row][col] is None:
                    choice = (row, col)
                    break
            if choice is not None:
                break
        if choice is None:
            solutions.append(tuple(tuple(row) for row in cells))
            return
        row, col = choice
        for value in (0, 1):
            nxt = [line[:] for line in cells]
            nxt[row][col] = value
            search(nxt)
            if len(solutions) >= limit:
                return

    search([[None] * size for _ in range(size)])
    return solutions


def count_solutions(row_clues, col_clues, size, limit=2):
    """Number of solutions found up to *limit* (``2`` means "not unique")."""
    return len(solve_clues(row_clues, col_clues, size, limit=limit))


# --------------------------------------------------------------------------- puzzle bank
_EASY_ART = (
    (
        "easy-heart", "爱心", "把喜欢画成一颗心",
        """
        .#.#.
        #####
        #####
        .###.
        ..#..
        """,
    ),
    (
        "easy-tree", "小树", "一棵圆圆的小树",
        """
        ..#..
        .###.
        #####
        ..#..
        ..#..
        """,
    ),
    (
        "easy-house", "小屋", "屋檐下有一扇小窗",
        """
        ..#..
        .###.
        #####
        #.#.#
        #.#.#
        """,
    ),
    (
        "easy-star", "星星", "夜空中最亮的那颗",
        """
        ..#..
        .###.
        #####
        .###.
        .#.#.
        """,
    ),
    (
        "easy-flower", "小花", "五片花瓣开在春天",
        """
        ..#..
        #.#.#
        .###.
        ..#..
        ..#..
        """,
    ),
    (
        "easy-boat", "小船", "小帆船准备出海",
        """
        ..#..
        .###.
        #####
        ..#..
        #####
        """,
    ),
)

_CLASSIC_ART = (
    (
        "classic-cat", "小猫", "喵，一只圆脸小猫",
        """
        #........#
        ##......##
        ###....###
        ####..####
        ##########
        ##########
        ##.####.##
        ##########
        .########.
        ..######..
        """,
    ),
    (
        "classic-mushroom", "蘑菇", "林间的小红伞",
        """
        ...####...
        ..######..
        .########.
        ##########
        ##.####.##
        #..####..#
        ....##....
        ...####...
        ....##....
        ...####...
        """,
    ),
    (
        "classic-sailboat", "帆船", "乘着风去远航",
        """
        .....#....
        ....##....
        ...###....
        ..####....
        .#####....
        .....#....
        .....#....
        .#######..
        ##########
        .#.#.#.#.#
        """,
    ),
    (
        "classic-rocket", "火箭", "三、二、一，点火",
        """
        ....##....
        ...####...
        ...####...
        ..######..
        ..##..##..
        ..##..##..
        ..######..
        ..##..##..
        .##.##.##.
        .#......#.
        """,
    ),
    (
        "classic-coffee", "咖啡", "一杯冒着热气的咖啡",
        """
        ..........
        .######...
        .#....#...
        .#....#.#.
        .#....#.##
        .#....#..#
        .#....#.##
        .######.#.
        ..####....
        ..........
        """,
    ),
    (
        "classic-umbrella", "雨伞", "下雨也要好好出门",
        """
        ....##....
        ...#..#...
        ..#.##.#..
        .#.####.#.
        ####..####
        ....##....
        ....##....
        ....##....
        ....##....
        ...####...
        """,
    ),
    (
        "classic-note", "音符", "哼一段轻快的小调",
        """
        ...######.
        ...#....#.
        ...#....#.
        ...#....#.
        ...#....#.
        .###..###.
        #####.####
        .###..###.
        ..........
        ..........
        """,
    ),
    (
        "classic-crown", "皇冠", "今天也要闪闪发光",
        """
        .#..#..#..
        .#..#..#..
        .##.#.##..
        .#.####.#.
        .########.
        ##########
        #.##..##.#
        ##########
        .#......#.
        ..######..
        """,
    ),
)


def _parse_art(art):
    """Return a tuple of ``0``/``1`` rows from a ``.``/``#`` bitmap."""
    lines = [line.strip() for line in art.strip().splitlines() if line.strip()]
    if not lines:
        raise ValueError("empty art")
    size = len(lines)
    rows = []
    for line in lines:
        if len(line) != size or any(char not in ".#" for char in line):
            raise ValueError("bad art row")
        rows.append(tuple(1 if char == "#" else 0 for char in line))
    return tuple(rows)


def _entry_from_art(difficulty, puzzle_id, title, subtitle, art):
    solution = _parse_art(art)
    size = len(solution)
    if size != DIFFICULTIES[difficulty]["size"]:
        raise ValueError(f"{puzzle_id}: expected a {DIFFICULTIES[difficulty]['size']}×{size} picture")
    clues = {
        "rows": tuple(line_clue(row) for row in solution),
        "cols": tuple(line_clue([solution[row][col] for row in range(size)]) for col in range(size)),
    }
    return {
        "id": puzzle_id,
        "difficulty": difficulty,
        "title": title,
        "subtitle": subtitle,
        "size": size,
        "solution": solution,
        "clues": clues,
    }


def _build_bank():
    bank = {"easy": [], "classic": []}
    for difficulty, items in (("easy", _EASY_ART), ("classic", _CLASSIC_ART)):
        for puzzle_id, title, subtitle, art in items:
            bank[difficulty].append(_entry_from_art(difficulty, puzzle_id, title, subtitle, art))
    return {key: tuple(value) for key, value in bank.items()}


PUZZLE_BANK = _build_bank()
_ENTRY_BY_ID = {
    entry["id"]: entry
    for entries in PUZZLE_BANK.values()
    for entry in entries
}


def entry_for(difficulty, puzzle_id):
    """The bank entry for *puzzle_id* when it belongs to *difficulty*, else ``None``."""
    entry = _ENTRY_BY_ID.get(puzzle_id) if type(puzzle_id) is str else None
    if entry is not None and entry["difficulty"] == difficulty:
        return entry
    return None


def validate_bank(bank=None, check_unique=True):
    """Check the bank's shape and (optionally) that every picture is unique.

    Returns a list of human-readable problems; an empty list means the bank is
    sound.  The uniqueness check uses :func:`count_solutions` from this module;
    the unit tests additionally verify every clue with an independent solver.
    """
    problems = []
    bank = PUZZLE_BANK if bank is None else bank
    if not isinstance(bank, dict):
        return ["bank must be a dict"]
    seen_ids = set()
    for difficulty in DIFFICULTY_ORDER:
        spec = DIFFICULTIES[difficulty]
        entries = bank.get(difficulty)
        if not isinstance(entries, (list, tuple)) or not entries:
            problems.append(f"{difficulty}: missing puzzles")
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                problems.append(f"{difficulty}: non-dict entry")
                continue
            puzzle_id = entry.get("id")
            title = entry.get("title")
            if type(puzzle_id) is not str or not puzzle_id:
                problems.append(f"{difficulty}: missing id")
                continue
            if puzzle_id in seen_ids:
                problems.append(f"{puzzle_id}: duplicate id")
            seen_ids.add(puzzle_id)
            if type(title) is not str or not title.strip():
                problems.append(f"{puzzle_id}: missing title")
            if entry.get("difficulty") != difficulty:
                problems.append(f"{puzzle_id}: difficulty mismatch")
            solution = entry.get("solution")
            size = spec["size"]
            if not _grid_of(solution, size):
                problems.append(f"{puzzle_id}: solution is not a {size}×{size} 0/1 grid")
                continue
            if entry.get("size") != size:
                problems.append(f"{puzzle_id}: size mismatch")
            clues = entry.get("clues")
            if not isinstance(clues, dict):
                problems.append(f"{puzzle_id}: missing clues")
                continue
            rows = clues.get("rows")
            cols = clues.get("cols")
            want_rows = tuple(line_clue(row) for row in solution)
            want_cols = tuple(line_clue([solution[row][col] for row in range(size)]) for col in range(size))
            if not isinstance(rows, (list, tuple)) or tuple(tuple(item) for item in rows) != want_rows:
                problems.append(f"{puzzle_id}: row clues disagree with solution")
            if not isinstance(cols, (list, tuple)) or tuple(tuple(item) for item in cols) != want_cols:
                problems.append(f"{puzzle_id}: column clues disagree with solution")
            if check_unique:
                found = count_solutions(want_rows, want_cols, size, limit=2)
                if found != 1:
                    problems.append(f"{puzzle_id}: expected exactly one solution, solver found {found}")
                elif found == 1 and not isinstance(entry.get("subtitle"), str):
                    problems.append(f"{puzzle_id}: missing subtitle")
    return problems


def _grid_of(value, size):
    """True for a list/tuple of *size* rows holding *size* plain 0/1 ints."""
    if not isinstance(value, (list, tuple)) or len(value) != size:
        return False
    for row in value:
        if not isinstance(row, (list, tuple)) or len(row) != size:
            return False
        if any(type(cell) is not int or cell not in (0, 1) for cell in row):
            return False
    return True


# --------------------------------------------------------------------------- state helpers
def _status(data):
    """Stored status with tolerant legacy fallbacks."""
    if not isinstance(data, dict):
        return "ready"
    status = data.get("status")
    if status in STATUSES:
        return status
    outcome = data.get("outcome")
    if outcome == "puzzle_win" or data.get("finished") is True:
        return "finished"
    if outcome == "stopped":
        return "stopped"
    return "ready"


def _outcome(status):
    return {"finished": "puzzle_win", "stopped": "stopped"}.get(status, "")


def _next_status(status):
    return "finished" if status in TERMINAL_STATUSES else "human"


def _history(data):
    """A fresh list copy of the stored undo history (never raises)."""
    raw = data.get("history") if isinstance(data, dict) else None
    return list(raw) if isinstance(raw, list) else []


def _history_entry_ok(entry, size):
    if not isinstance(entry, dict):
        return False
    row, col = entry.get("row"), entry.get("col")
    if type(row) is not int or type(col) is not int or not (0 <= row < size and 0 <= col < size):
        return False
    before, after = entry.get("before"), entry.get("after")
    if type(before) is not int or type(after) is not int:
        return False
    if before not in CELL_VALUES or after not in CELL_VALUES or before == after:
        return False
    source = entry.get("source")
    if source is not None and source not in EDIT_SOURCES:
        return False
    return True


def _cells_ok(cells, size):
    if not isinstance(cells, list) or len(cells) != size:
        return False
    for row in cells:
        if not isinstance(row, list) or len(row) != size:
            return False
        if any(type(value) is not int or value not in CELL_VALUES for value in row):
            return False
    return True


def _same_grid(raw, expected):
    if not isinstance(raw, (list, tuple)) or len(raw) != len(expected):
        return False
    for row, want in zip(raw, expected):
        if not isinstance(row, (list, tuple)) or len(row) != len(want):
            return False
        if any(type(value) is not int or value != target for value, target in zip(row, want)):
            return False
    return True


def _same_clues(raw, expected, size):
    if not isinstance(raw, dict):
        return False
    for key in ("rows", "cols"):
        lines = raw.get(key)
        want_lines = expected[key]
        if not isinstance(lines, (list, tuple)) or len(lines) != size:
            return False
        for line, want in zip(lines, want_lines):
            if not isinstance(line, (list, tuple)):
                return False
            if any(type(value) is not int or value != target for value, target in zip(line, want)):
                return False
            if len(line) != len(want):
                return False
    return True


def _normalize_best_times(raw):
    """Copy only valid per-tier times into a complete two-key mapping."""
    result = {difficulty: None for difficulty in DIFFICULTY_ORDER}
    if isinstance(raw, dict):
        for difficulty in DIFFICULTY_ORDER:
            value = raw.get(difficulty)
            if _valid_best_time(value):
                result[difficulty] = value
    return result


def _previous_difficulty(previous_view):
    """Read only a plain, known ``difficulty`` id from a prior public view."""
    if not isinstance(previous_view, dict):
        return DEFAULT_DIFFICULTY
    value = previous_view.get("difficulty")
    if type(value) is not str:
        return DEFAULT_DIFFICULTY
    return value if value in DIFFICULTIES else DEFAULT_DIFFICULTY


def _previous_puzzle_id(previous_view, difficulty):
    """The previous round's picture id when it belongs to *difficulty*."""
    if not isinstance(previous_view, dict):
        return None
    value = previous_view.get("puzzle_id")
    if type(value) is not str:
        return None
    entry = _ENTRY_BY_ID.get(value)
    if entry is not None and entry["difficulty"] == difficulty:
        return value
    return None


def _previous_best_times(previous_view):
    """Read per-tier best times from a prior public view only.

    Primary source is the ``best_times`` mapping that :meth:`public` emits;
    the ``difficulties`` list and the previous tier's scalar ``best_time`` are
    accepted as compatible fallbacks.  Everything is range-checked and only
    these record fields are ever read.
    """
    result = {difficulty: None for difficulty in DIFFICULTY_ORDER}
    if not isinstance(previous_view, dict):
        return result
    raw = previous_view.get("best_times")
    if isinstance(raw, dict):
        for difficulty in DIFFICULTY_ORDER:
            value = raw.get(difficulty)
            if _valid_best_time(value):
                result[difficulty] = value
    entries = previous_view.get("difficulties")
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            key = entry.get("id")
            if type(key) is not str or key not in DIFFICULTIES or result[key] is not None:
                continue
            value = entry.get("best_time")
            if _valid_best_time(value):
                result[key] = value
    difficulty = _previous_difficulty(previous_view)
    if result[difficulty] is None:
        value = previous_view.get("best_time")
        if _valid_best_time(value):
            result[difficulty] = value
    return result


def _incorrect_cells(cells, solution):
    """Cells whose mark differs from the ideal mark (fill for 1, cross for 0)."""
    size = len(solution)
    wrong = []
    for row in range(size):
        for col in range(size):
            want = CELL_FILLED if solution[row][col] else CELL_CROSSED
            if cells[row][col] != want:
                wrong.append((row, col))
    return wrong


def _is_solved(cells, solution):
    """True when every picture cell is filled and no other cell is filled."""
    size = len(solution)
    for row in range(size):
        for col in range(size):
            if solution[row][col]:
                if cells[row][col] != CELL_FILLED:
                    return False
            elif cells[row][col] == CELL_FILLED:
                return False
    return True


def _solved_picture(solution):
    """The finished picture: solution 1 -> fill, everything else -> cross."""
    return [[CELL_FILLED if value else CELL_CROSSED for value in row] for row in solution]


def _filled_line_clue(line):
    """Run clue of the filled marks only (crosses and blanks both count as empty)."""
    return line_clue([1 if cell == CELL_FILLED else 0 for cell in line])


def _cell_word(value):
    return {CELL_EMPTY: "空白", CELL_FILLED: "涂色", CELL_CROSSED: "×"}.get(value, "空白")


# --------------------------------------------------------------------------- input parsing
def _unique_object(pairs):
    """``json.loads`` hook that rejects duplicate keys instead of hiding them."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _decode_payload(text):
    """Decode a JSON object from a string or a dict; anything else is ``None``."""
    if isinstance(text, dict):
        return text
    if isinstance(text, str):
        raw = text.strip()
        if not raw or len(raw) > MAX_PAYLOAD:
            return None
        try:
            payload = json.loads(raw, object_pairs_hook=_unique_object)
        except (ValueError, RecursionError):
            return None
        return payload if isinstance(payload, dict) else None
    return None


def parse_payload(text):
    """Turn an api.move payload into a validated command tuple, or ``None``.

    Shapes::

        ("fill" | "cross" | "clear", row, col)
        ("undo" | "reset" | "hint",)
        ("level", target)

    The checks are deliberately strict: only the documented keys, a plain
    string action, plain integer coordinates and a plain string level value
    survive.  Duplicate keys, booleans, floats, numeric strings, extra fields,
    oversized payloads and malformed JSON all yield ``None`` -- callers never
    mutate state for a ``None``.
    """
    payload = _decode_payload(text)
    if payload is None:
        return None
    action = payload.get("action")
    if type(action) is not str or action not in ACTIONS:
        return None
    keys = set(payload)
    if action in CELL_ACTIONS:
        if keys != CELL_KEYS:
            return None
        row, col = payload.get("row"), payload.get("col")
        if type(row) is not int or type(col) is not int:
            return None
        return action, row, col
    if action == ACTION_LEVEL:
        if keys != LEVEL_KEYS:
            return None
        target = payload.get("value")
        if type(target) is not str or target not in DIFFICULTIES:
            return None
        return action, target
    if keys != SIMPLE_KEYS:
        return None
    return (action,)


# --------------------------------------------------------------------------- event views
def _event_view(raw, size, seq_fallback=0, status=None):
    """Whitelist-copy a stored ``last_event``; garbage becomes ``start``."""
    seq = _nonneg(seq_fallback)
    if not isinstance(raw, dict):
        return {"seq": seq, "type": "start"}
    if type(raw.get("seq")) is int and raw["seq"] >= 0:
        seq = raw["seq"]
    kind = raw.get("type")
    if kind not in EVENT_TYPES:
        return {"seq": seq, "type": "start"}
    if status is not None:
        if kind == "win" and status != "finished":
            return {"seq": seq, "type": "start"}
        if kind == "stopped" and status != "stopped":
            return {"seq": seq, "type": "start"}
    event = {"seq": seq, "type": kind}
    if kind in ("fill", "cross", "clear", "hint", "undo", "win"):
        row, col = raw.get("row"), raw.get("col")
        if type(row) is int and type(col) is int and 0 <= row < size and 0 <= col < size:
            event["row"] = row
            event["col"] = col
            mark = raw.get("mark")
            if type(mark) is int and mark in CELL_VALUES:
                event["mark"] = mark
        if kind == "undo":
            source = raw.get("source")
            if source in EDIT_SOURCES:
                event["source"] = source
        if kind == "win":
            if isinstance(raw.get("new_best_time"), bool):
                event["new_best_time"] = raw["new_best_time"]
            if type(raw.get("via_hint")) is bool:
                event["via_hint"] = raw["via_hint"]
            for key in ("moves", "elapsed", "hints_used"):
                event[key] = _nonneg(raw.get(key))
    elif kind in ("level", "reset"):
        level = raw.get("difficulty")
        if type(level) is str and level in DIFFICULTIES:
            event["difficulty"] = level
    return event


def _event_summary(event, size):
    """One concise Chinese phrase describing a public event."""
    if not isinstance(event, dict):
        return ""
    kind = event.get("type")
    row, col = event.get("row"), event.get("col")
    spot = (f"第 {row + 1} 行第 {col + 1} 列"
            if type(row) is int and type(col) is int and 0 <= row < size and 0 <= col < size else "")
    if kind == "start":
        return "尚未开始"
    if kind == "fill":
        return f"{spot}涂上颜色" if spot else "涂了一格"
    if kind == "cross":
        return f"{spot}标上 ×" if spot else "标了一个 ×"
    if kind == "clear":
        return f"清空{spot}" if spot else "清空了一格"
    if kind == "undo":
        source = event.get("source")
        if source == "hint":
            return f"撤销了提示（{spot}）" if spot else "撤销了提示"
        return f"撤销上一步（{spot}）" if spot else "撤销上一步"
    if kind == "reset":
        return "重来本题（回到空盘面）"
    if kind == "level":
        level = event.get("difficulty")
        if type(level) is str and level in DIFFICULTIES:
            return f"切换到「{DIFFICULTIES[level]['name']}」难度"
        return "切换难度"
    if kind == "hint":
        return f"提示点亮了{spot}" if spot else "用了一次提示"
    if kind == "win":
        return "完成整幅数织"
    if kind == "stopped":
        return "主动结束了本局"
    return ""


# --------------------------------------------------------------------------- game
class NonogramGame(Game):
    """Nonogram / Picross with a curated uniquely-solvable picture bank."""

    name = "数织"
    short_name = "数织"
    aliases = (
        "nonogram", "数织", "picross", "像素画", "逻辑画", "绘图方块",
        "nonogram puzzle", "pixel puzzle", "paint by numbers logic",
        "griddler", "数织游戏", "数织谜题", "方块逻辑画",
    )
    # Card copy only: the game-library card clamps descriptions to two lines, so
    # the short hook lives here while the full rules live in opening/instructions.
    description = "按行列数字涂格，还原一幅隐藏的像素画。"
    icon = "织"
    category = PUZZLE_GAMES
    duration = "3–8 分钟"
    web_script = "games/nonogram.js"
    player_roles = {
        "human": "用户玩家（或好友队），负责读线索、在数织棋盘上填色/标 ×、撤销和要提示",
        "ai": "你，AI伙伴，陪玩、观察线索与进度、用自然语言讲推理思路和鼓励，不直接报答案",
    }
    quick_messages = (
        ("给点思路", "看看现在这盘数织的行列线索，帮我找一处能确定下来的格子或一行/一列，讲讲怎么推，但别直接替我涂。"),
        ("现在涂哪好？", "看看现在这盘数织的进度，给我一个值得先下手的方向，并说说为什么，别直接替我下笔。"),
        ("夸夸这一步", "看看我最近在数织里落下的几笔，夸夸我的读线索和排除思路吧。"),
        ("歇一会儿", "盯着数织看久了有点眼花，陪我聊两句放松一下，回来再继续织。"),
    )

    def __init__(self, clock=None):
        # Tests may inject a deterministic clock; rule state itself is JSON-only.
        self._clock = clock if callable(clock) else _now
        # Most recently served picture ids per tier, so consecutive rounds differ.
        self._recent = {difficulty: [] for difficulty in DIFFICULTY_ORDER}

    # --------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        """Deal a fresh classic (10×10) picture in the ready state."""
        return self._fresh_state(DEFAULT_DIFFICULTY, None, rng)

    def restart(self, config, rng, previous_view):
        """Start a fresh picture, keeping only safe previous difficulty/best times.

        Only already-public fields are read from *previous_view*: the plain
        ``difficulty`` id, validated per-tier ``best_times`` (with compatible
        fallbacks) and the plain ``puzzle_id`` when it belongs to the kept
        tier, used solely to avoid dealing the very same picture twice in a
        row.  No cells, solution, history, status or clock is ever trusted.
        """
        difficulty = _previous_difficulty(previous_view)
        best_times = _previous_best_times(previous_view)
        avoid = _previous_puzzle_id(previous_view, difficulty)
        return self._fresh_state(difficulty, best_times, rng, avoid=(avoid,) if avoid else ())

    def _pick_entry(self, difficulty, rng, avoid=()):
        """Pick a bank picture with *rng*, skipping recently served ids."""
        bank = PUZZLE_BANK[difficulty]
        blocked = set(self._recent.get(difficulty, ()))
        blocked.update(item for item in avoid if type(item) is str)
        candidates = [entry for entry in bank if entry["id"] not in blocked]
        if not candidates:
            avoid_set = {item for item in avoid if type(item) is str}
            candidates = [entry for entry in bank if entry["id"] not in avoid_set]
        if not candidates:
            candidates = list(bank)
        chosen = None
        try:
            chooser = getattr(rng, "choice", None)
        except Exception:  # a hostile rng object must never break a new round
            chooser = None
        if callable(chooser):
            try:
                chosen = chooser(candidates)
            except Exception:
                chosen = None
        if not isinstance(chosen, dict) or all(chosen.get("id") != entry["id"] for entry in candidates):
            chosen = candidates[0]
        else:
            chosen = next(entry for entry in candidates if entry["id"] == chosen.get("id"))
        self._remember(difficulty, chosen["id"])
        return chosen

    def _remember(self, difficulty, puzzle_id):
        """Remember a served/left picture id (most recent last, at most two)."""
        if difficulty not in DIFFICULTIES or type(puzzle_id) is not str:
            return
        recent = self._recent.setdefault(difficulty, [])
        if recent and recent[-1] == puzzle_id:
            return
        if puzzle_id in recent:
            recent.remove(puzzle_id)
        recent.append(puzzle_id)
        del recent[:-2]

    def _fresh_state(self, difficulty, best_times, rng, avoid=()):
        entry = self._pick_entry(difficulty, rng, avoid)
        state = self._state_from_entry(entry, best_times)
        return state

    @staticmethod
    def _state_from_entry(entry, best_times=None):
        size = entry["size"]
        solution = [list(row) for row in entry["solution"]]
        clues = {
            "rows": [list(clue) for clue in entry["clues"]["rows"]],
            "cols": [list(clue) for clue in entry["clues"]["cols"]],
        }
        return {
            "difficulty": entry["difficulty"],
            "puzzle_id": entry["id"],
            "title": entry["title"],
            "subtitle": entry["subtitle"],
            "size": size,
            "solution": solution,
            "clues": clues,
            "cells": [[CELL_EMPTY] * size for _ in range(size)],
            "status": "ready",
            "outcome": "",
            "moves": 0,
            "history": [],
            "hints_used": 0,
            "started_at": None,
            "ended_at": None,
            "paused_at": None,
            "best_times": _normalize_best_times(best_times),
            "new_best": False,
            "new_best_time": False,
            "event_seq": 0,
            "last_event": {"seq": 0, "type": "start"},
        }

    def _fallback_state(self, difficulty=DEFAULT_DIFFICULTY, best_times=None):
        """A safe, well-formed, already-stopped state for a damaged save."""
        difficulty = resolve_difficulty(difficulty)
        state = self._state_from_entry(PUZZLE_BANK[difficulty][0], best_times)
        state["status"] = "stopped"
        state["outcome"] = "stopped"
        state["event_seq"] = 1
        state["last_event"] = {"seq": 1, "type": "stopped"}
        return state

    # ---------------------------------------------------------- room lifecycle
    def on_pause(self, data, now):
        """Freeze a started round's clock at *now* while the room is paused.

        Only a non-terminal round whose timer is already running is marked; a
        ready round, a finished/stopped round, an already paused round and an
        invalid ``now`` are left untouched.  The first pause timestamp wins so
        repeated pause notifications are idempotent.
        """
        if not isinstance(data, dict):
            return
        if data.get("status") in TERMINAL_STATUSES or _status(data) in TERMINAL_STATUSES:
            return
        started_at = _number(data.get("started_at"))
        if started_at is None:
            return
        existing = _number(data.get("paused_at"))
        if existing is not None and existing >= started_at:
            return
        current = _number(now)
        if current is None or current < started_at:
            return
        data["paused_at"] = current

    def on_resume(self, data, now):
        """Resume a paused round, excluding the paused span from ``elapsed``.

        The pause duration (``now - paused_at``, never negative, capped at
        ``ended_at`` for a round that ended while paused) is added to
        ``started_at`` before ``paused_at`` is cleared.  Repeated resumes,
        legacy data without ``paused_at`` and invalid timestamps are safe
        no-ops; a malformed ``paused_at`` marker is simply cleared.  Terminal
        rounds only drop the marker and keep their recorded elapsed time.
        """
        if not isinstance(data, dict):
            return
        if "paused_at" not in data:
            return
        paused_at = _number(data.get("paused_at"))
        if data.get("paused_at") is None:
            return
        if paused_at is None:
            data["paused_at"] = None
            return
        current = _number(now)
        if current is None:
            return  # keep the frozen marker until a usable resume time arrives
        started_at = _number(data.get("started_at"))
        if started_at is not None and paused_at < started_at:
            data["paused_at"] = None  # stale marker from before the round started
            return
        ended_at = _number(data.get("ended_at"))
        if started_at is not None:
            limit = ended_at if ended_at is not None else current
            cutoff = min(current, limit)
            duration = max(0.0, cutoff - paused_at)
            if duration:
                shifted = started_at + duration
                if math.isfinite(shifted):
                    data["started_at"] = shifted
        data["paused_at"] = None

    def _settle_pause(self, data):
        """A board edit arriving while paused resumes the clock first."""
        if data.get("paused_at") is not None:
            self.on_resume(data, self._clock_now())

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    # ------------------------------------------------------------------ public
    def public(self, data, viewer="human"):
        """Explicit allowlist of public state; never return the private dict.

        Missing or damaged state falls back to a safe, already-stopped view of
        a fresh picture from the stored tier (keeping any salvageable records),
        so the client can always render something and offer “再来一局”.
        """
        try:
            if self._state_ok(data):
                return self._view(data)
        except Exception:  # noqa: BLE001 - a view must never crash the room
            pass
        return self._fallback_view(data)

    def _view(self, data):
        difficulty = data["difficulty"]
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        spec = DIFFICULTIES[difficulty]
        size = entry["size"]
        solution = entry["solution"]
        status = _status(data)
        stored_cells = data["cells"]
        if status == "finished":
            cells = _solved_picture(solution)
        else:
            cells = [list(row) for row in stored_cells]
        rows_clues = [list(clue) for clue in entry["clues"]["rows"]]
        cols_clues = [list(clue) for clue in entry["clues"]["cols"]]
        total = size * size

        marked = sum(1 for row in cells for value in row if value != CELL_EMPTY)
        filled = sum(1 for row in cells for value in row if value == CELL_FILLED)
        crossed = sum(1 for row in cells for value in row if value == CELL_CROSSED)
        fill_target = sum(clue_total(clue) for clue in entry["clues"]["rows"])
        percent = (marked * 100 + total // 2) // total if total else 0
        rows_done = [
            _filled_line_clue([cells[row][col] for col in range(size)]) == entry["clues"]["rows"][row]
            for row in range(size)
        ]
        cols_done = [
            _filled_line_clue([cells[row][col] for row in range(size)]) == entry["clues"]["cols"][col]
            for col in range(size)
        ]
        completed_rows = sum(1 for value in rows_done if value)
        completed_cols = sum(1 for value in cols_done if value)

        history = _history(data)
        undo_available = (
            status in ("ready", "playing")
            and len(history) > 0
            and _history_entry_ok(history[-1], size)
        )
        hint_available = status in ("ready", "playing") and bool(_incorrect_cells(stored_cells, solution))

        best_times = _normalize_best_times(data.get("best_times"))
        best_time = best_times[difficulty]
        new_best_time = status == "finished" and data.get("new_best_time") is True and best_time is not None
        started_at = _number(data.get("started_at"))
        elapsed = self._elapsed(data)
        moves = _nonneg(data.get("moves"))
        hints_used = _nonneg(data.get("hints_used"))
        event_seq = _nonneg(data.get("event_seq"))
        last_event = _event_view(data.get("last_event"), size, event_seq, status)

        index = next(
            (position for position, item in enumerate(PUZZLE_BANK[difficulty], start=1)
             if item["id"] == entry["id"]),
            1,
        )
        difficulties = [
            {
                "id": key,
                "name": DIFFICULTIES[key]["name"],
                "size": DIFFICULTIES[key]["size"],
                "best_time": best_times[key],
                "count": len(PUZZLE_BANK[key]),
                "tagline": DIFFICULTIES[key]["tagline"],
            }
            for key in DIFFICULTY_ORDER
        ]
        progress = {
            "marked": marked,
            "filled": filled,
            "crossed": crossed,
            "total": total,
            "fill_target": fill_target,
            "percent": percent,
            "rows_done": rows_done,
            "cols_done": cols_done,
            "completed_rows": completed_rows,
            "completed_cols": completed_cols,
        }
        return {
            "game_name": self.name,
            "puzzle_id": entry["id"],
            "puzzle_index": index,
            "puzzle_count": len(PUZZLE_BANK[difficulty]),
            "title": entry["title"],
            "subtitle": entry["subtitle"],
            "difficulty": difficulty,
            "difficulty_name": spec["name"],
            "size": size,
            "difficulties": difficulties,
            "clues": {"rows": rows_clues, "cols": cols_clues},
            "cells": cells,
            "status": status,
            "finished": status in TERMINAL_STATUSES,
            "outcome": _outcome(status),
            "next": _next_status(status),
            "moves": moves,
            "hints_used": hints_used,
            "elapsed": elapsed,
            "started_at": started_at,
            "started": started_at is not None,
            "best_time": best_time,
            "best_times": best_times,
            "new_best_time": new_best_time,
            "new_best": new_best_time,
            "undo_available": undo_available,
            "hint_available": hint_available,
            "last_event": last_event,
            "progress": progress,
            "filled": filled,
            "marked": marked,
            "crossed": crossed,
            "total": total,
            "fill_target": fill_target,
            "rows_done": rows_done,
            "cols_done": cols_done,
            "completed_rows": completed_rows,
            "completed_cols": completed_cols,
        }

    def _fallback_view(self, data):
        """Safe stopped view for a corrupt or missing private state."""
        try:
            difficulty = _previous_difficulty(data)
            best_times = _previous_best_times(data)
            state = self._fallback_state(difficulty, best_times)
            return self._view(state)
        except Exception:  # noqa: BLE001 - the final safety net
            difficulty = DEFAULT_DIFFICULTY
            spec = DIFFICULTIES[difficulty]
            entry = PUZZLE_BANK[difficulty][0]
            size = entry["size"]
            zeros = [[CELL_EMPTY] * size for _ in range(size)]
            none_times = {key: None for key in DIFFICULTY_ORDER}
            difficulties = [
                {"id": key, "name": DIFFICULTIES[key]["name"], "size": DIFFICULTIES[key]["size"],
                 "best_time": None, "count": len(PUZZLE_BANK[key]), "tagline": DIFFICULTIES[key]["tagline"]}
                for key in DIFFICULTY_ORDER
            ]
            progress = {
                "marked": 0, "filled": 0, "crossed": 0, "total": size * size,
                "fill_target": sum(clue_total(clue) for clue in entry["clues"]["rows"]),
                "percent": 0, "rows_done": [False] * size, "cols_done": [False] * size,
                "completed_rows": 0, "completed_cols": 0,
            }
            return {
                "game_name": self.name, "puzzle_id": entry["id"], "puzzle_index": 1,
                "puzzle_count": len(PUZZLE_BANK[difficulty]), "title": entry["title"],
                "subtitle": entry["subtitle"], "difficulty": difficulty, "difficulty_name": spec["name"],
                "size": size, "difficulties": difficulties,
                "clues": {"rows": [list(clue) for clue in entry["clues"]["rows"]],
                          "cols": [list(clue) for clue in entry["clues"]["cols"]]},
                "cells": zeros, "status": "stopped", "finished": True, "outcome": "stopped",
                "next": "finished", "moves": 0, "hints_used": 0, "elapsed": 0,
                "started_at": None, "started": False, "best_time": None, "best_times": none_times,
                "new_best_time": False, "new_best": False, "undo_available": False,
                "hint_available": False, "last_event": {"seq": 0, "type": "start"},
                "progress": progress, "filled": 0, "marked": 0, "crossed": 0,
                "total": size * size, "fill_target": progress["fill_target"],
                "rows_done": [False] * size, "cols_done": [False] * size,
                "completed_rows": 0, "completed_cols": 0,
            }

    # ------------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        """Apply one allowlisted human command to *data* and return a Turn.

        Never raises on hostile input.  Invalid, illegal, locked and terminal
        requests return an explanatory Turn without mutating any field.
        """
        if not isinstance(data, dict) or not self._state_ok(data):
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        command = parse_payload(text)
        if command is None:
            return Turn(_INVALID_COMMAND_TEXT, generated=True)
        kind = command[0]
        if kind == ACTION_LEVEL:
            return self._level(data, command[1], rng)
        if kind == ACTION_HINT:
            return self._apply_hint(data)
        status = _status(data)
        if status in TERMINAL_STATUSES:
            return self._terminal_turn(status)
        if kind == ACTION_UNDO:
            return self._undo(data)
        if kind == ACTION_RESET:
            return self._reset(data)
        return self._mark(data, command[1], command[2], kind)

    def _terminal_turn(self, status):
        if status == "finished":
            return Turn(
                "这一局数织已经完成啦，点“再来一局”可以换一幅同档新图；新一局第一步之前还能换难度。"
                "这一步没有改动棋盘。",
                "relaxed", True, "puzzle_win", generated=True,
            )
        return Turn(
            "这一局数织已经收起来了，点“再来一局”重新开始吧。这一步没有改动棋盘。",
            "relaxed", True, "stopped", generated=True,
        )

    def _mark(self, data, row, col, kind):
        difficulty = data["difficulty"]
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        size = entry["size"]
        if type(row) is not int or type(col) is not int or not (0 <= row < size and 0 <= col < size):
            return Turn(
                f"位置超出棋盘范围了：行和列都要在 0–{size - 1} 之间。这一步没有生效，也不计步。",
                generated=True,
            )
        status = _status(data)
        if status in TERMINAL_STATUSES:
            return self._terminal_turn(status)
        cells = [list(line) for line in data["cells"]]
        before = cells[row][col]
        if kind == ACTION_FILL:
            after = CELL_EMPTY if before == CELL_FILLED else CELL_FILLED
        elif kind == ACTION_CROSS:
            after = CELL_EMPTY if before == CELL_CROSSED else CELL_CROSSED
        else:  # clear
            after = CELL_EMPTY
        where = f"第 {row + 1} 行第 {col + 1} 列"
        if after == before:
            if kind == ACTION_CLEAR:
                return Turn(f"{where}本来就是空白，不用再清空。这一步没有生效，也不计步。", generated=True)
            label = "涂色" if kind == ACTION_FILL else "×"
            return Turn(f"{where}已经是{label}了，再点一下才会取消。这一步没有生效，也不计步。", generated=True)

        self._settle_pause(data)
        first = _number(data.get("started_at")) is None
        history = _history(data)
        history.append({"row": row, "col": col, "before": before, "after": after, "source": kind})
        if len(history) > MAX_HISTORY:
            del history[:-MAX_HISTORY]
        moves = _nonneg(data.get("moves")) + 1
        cells[row][col] = after
        data["cells"] = cells
        data["history"] = history
        data["moves"] = moves
        data["hints_used"] = _nonneg(data.get("hints_used"))
        data["new_best"] = False
        data["new_best_time"] = False
        data["ended_at"] = None
        if first:
            data["started_at"] = self._clock_now()
            data["status"] = "playing"
        elif status == "ready":
            data["status"] = "playing"

        if _is_solved(cells, entry["solution"]):
            return self._win(data, row=row, col=col, mark=after)

        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": kind, "row": row, "col": col, "mark": after}
        return Turn(self._after_edit_text(data, entry, kind, where, before, after, first),
                    "playful", generated=True)

    def _after_edit_text(self, data, entry, kind, where, before, after, first):
        size = entry["size"]
        cells = data["cells"]
        marked = sum(1 for line in cells for value in line if value != CELL_EMPTY)
        filled = sum(1 for line in cells for value in line if value == CELL_FILLED)
        total = size * size
        fill_target = sum(clue_total(clue) for clue in entry["clues"]["rows"])
        lead = "落笔成功，计时开始！" if first else ""
        if kind == ACTION_FILL:
            verb = "涂上了颜色" if after == CELL_FILLED else "擦掉了涂色"
        elif kind == ACTION_CROSS:
            verb = "标上了 ×" if after == CELL_CROSSED else "擦掉了 ×"
        else:
            verb = "恢复成空白"
        return (
            f"{lead}{where}{verb}。目前共标记 {marked}/{total} 格，其中填色 {filled}/{fill_target} 格。"
        )

    def _undo(self, data):
        status = _status(data)
        if status in TERMINAL_STATUSES:
            return self._terminal_turn(status)
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        size = entry["size"]
        history = _history(data)
        if not history:
            return Turn(
                "现在没有可以撤销的步骤；涂色、标 × 或提示之后才能撤销。这一步没有生效。",
                generated=True,
            )
        last = history[-1]
        if not _history_entry_ok(last, size):
            data["history"] = history[:-1]
            return Turn(
                "上一步的撤销记录不完整，已经跳过；棋盘其余内容没有改动，可以继续操作。",
                generated=True,
            )
        self._settle_pause(data)
        history.pop()
        row, col = last["row"], last["col"]
        before = last["before"]
        source = last.get("source")
        cells = [list(line) for line in data["cells"]]
        cells[row][col] = before
        moves = max(0, _nonneg(data.get("moves")) - 1)
        data["cells"] = cells
        data["history"] = history
        data["moves"] = moves
        data["new_best"] = False
        data["new_best_time"] = False
        data["ended_at"] = None
        seq = self._next_seq(data)
        event = {"seq": seq, "type": "undo", "row": row, "col": col, "mark": before}
        if source in EDIT_SOURCES:
            event["source"] = source
        data["last_event"] = event
        where = f"第 {row + 1} 行第 {col + 1} 列"
        undone = "刚才的提示" if source == "hint" else "上一步"
        tail = ""
        if moves == 0:
            tail = "已回到空盘面，但本局已经开始计时、难度保持锁定；想重新选难度可以点“重来”。"
        hint_note = "提示次数已计入不会退回；" if source == "hint" else ""
        return Turn(
            f"撤销了{undone}：{where}现在是{_cell_word(before)}。当前计为 {moves} 步，"
            f"用时 {self._elapsed(data)} 秒（计时不会倒退）。{hint_note}{tail}",
            "playful", generated=True,
        )

    def _reset(self, data):
        status = _status(data)
        if status in TERMINAL_STATUSES:
            return self._terminal_turn(status)
        difficulty = data["difficulty"]
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        best_times = _previous_best_times(data)
        old_seq = _nonneg(data.get("event_seq"))
        fresh = self._state_from_entry(entry, best_times)
        fresh["event_seq"] = old_seq
        data.clear()
        data.update(fresh)
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "reset"}
        return Turn(
            f"已重来本题：《{entry['title']}》回到空盘面，计时、步数、提示和撤销记录都已清零，"
            "最佳用时保留；第一步之前可以重新选择难度。",
            "relaxed", generated=True,
        )

    def _level(self, data, target, rng):
        current = data["difficulty"]
        current_entry = _ENTRY_BY_ID[data["puzzle_id"]]
        current_name = DIFFICULTIES[current]["name"]
        current_size = DIFFICULTIES[current]["size"]
        if self._level_locked(data):
            if _status(data) in TERMINAL_STATUSES:
                status = _status(data)
                return Turn(
                    f"这一局已经结束，「{current_name}」{current_size}×{current_size} 难度已锁定，不能再切换；"
                    "点“再来一局”会沿用当前难度开始新一局，新一局第一步之前可以再换难度。这一步没有改动棋盘。",
                    "relaxed", True, _outcome(status), generated=True,
                )
            return Turn(
                f"难度已经锁定在「{current_name}」（{current_size}×{current_size}）了：第一次有效落子（包括提示）之后就不能再换；"
                "想重新选难度可以先点“重来”回到空盘面，或等这局结束点“再来一局”。这一步没有改动棋盘。",
                generated=True,
            )
        best_times = _previous_best_times(data)
        old_seq = _nonneg(data.get("event_seq"))
        self._remember(current, current_entry["id"])
        entry = self._pick_entry(target, rng, avoid=(current_entry["id"],))
        fresh = self._state_from_entry(entry, best_times)
        fresh["event_seq"] = old_seq
        data.clear()
        data.update(fresh)
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "level", "difficulty": target}
        spec = DIFFICULTIES[target]
        if target == current:
            return Turn(
                f"已换一道「{spec['name']}」{spec['size']}×{spec['size']} 新题：《{entry['title']}》——{entry['subtitle']}。"
                "盘面已清空、计时还没开始，最佳用时保留着。",
                "playful", generated=True,
            )
        return Turn(
            f"已切换到「{spec['name']}」难度：{spec['size']}×{spec['size']}《{entry['title']}》——{entry['subtitle']}。"
            "盘面已清空、还没有开始计时，第一步落下后锁定难度；各档最佳用时都保留着。",
            "playful", generated=True,
        )

    @staticmethod
    def _level_locked(data):
        if not isinstance(data, dict):
            return True
        if _status(data) != "ready":
            return True
        if data.get("started_at") is not None:
            return True
        if _nonneg(data.get("moves")) > 0:
            return True
        cells = data.get("cells")
        if isinstance(cells, list):
            for row in cells:
                if isinstance(row, list) and any(type(value) is int and value != 0 for value in row):
                    return True
        return False

    # -------------------------------------------------------------------- hint
    def hint(self, data):
        """Reveal one not-yet-correct cell (fill for 1, cross for 0).

        The hint is a real, undoable move: it mutates the cell, starts the
        clock if needed, increments ``moves`` and ``hints_used`` and may finish
        the picture.  It never writes a best record unless it finishes a win.
        """
        if not isinstance(data, dict) or not self._state_ok(data):
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        return self._apply_hint(data)

    def _apply_hint(self, data):
        status = _status(data)
        if status == "finished":
            return Turn(
                "这一局已经完成啦，不需要提示了；点“再来一局”可以换一幅同档新图。",
                "relaxed", True, "puzzle_win", generated=True,
            )
        if status == "stopped":
            return Turn(
                "这一局已经收起来了，点“再来一局”重新开始后再要提示吧。这一步没有改动棋盘。",
                "relaxed", True, "stopped", generated=True,
            )
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        size = entry["size"]
        solution = entry["solution"]
        cells = [list(line) for line in data["cells"]]
        pool = _incorrect_cells(cells, solution)
        if not pool:
            return Turn(
                "所有格子都已经标对了，没有需要提示的地方；如果画面还没完成，点“重来”再试一次吧。",
                generated=True,
            )
        hints_used = _nonneg(data.get("hints_used"))
        row, col = pool[hints_used % len(pool)]
        before = cells[row][col]
        target = CELL_FILLED if solution[row][col] else CELL_CROSSED
        self._settle_pause(data)
        first = _number(data.get("started_at")) is None
        history = _history(data)
        history.append({"row": row, "col": col, "before": before, "after": target, "source": ACTION_HINT})
        if len(history) > MAX_HISTORY:
            del history[:-MAX_HISTORY]
        cells[row][col] = target
        data["cells"] = cells
        data["history"] = history
        data["moves"] = _nonneg(data.get("moves")) + 1
        data["hints_used"] = hints_used + 1
        data["new_best"] = False
        data["new_best_time"] = False
        data["ended_at"] = None
        if first:
            data["started_at"] = self._clock_now()
            data["status"] = "playing"
        elif status == "ready":
            data["status"] = "playing"
        where = f"第 {row + 1} 行第 {col + 1} 列"
        if _is_solved(cells, solution):
            return self._win(data, row=row, col=col, mark=target, via_hint=True)
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "hint", "row": row, "col": col, "mark": target}
        mark_text = "涂上了颜色" if target == CELL_FILLED else "标上了 ×"
        if target == CELL_FILLED:
            why = "这一格应该填色"
        else:
            why = "这一格应该留白"
        lead = "第一步由提示点亮，计时开始！" if first else ""
        return Turn(
            f"{lead}提示：{where}{why}，已经帮你{mark_text}（{_cell_word(before)} → {_cell_word(target)}）。"
            f"这是第 {hints_used + 1} 次提示，算作一步、可以撤销，计时不会因此停下；"
            f"目前共标记 {sum(1 for line in cells for value in line if value != CELL_EMPTY)}/{size * size} 格。",
            "curious", generated=True,
        )

    # ---------------------------------------------------------------- endings
    def _win(self, data, row=None, col=None, mark=None, via_hint=False):
        """Freeze the clock, convert the board to the full picture, save the best."""
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        difficulty = data["difficulty"]
        solution = entry["solution"]
        now = self._clock_now()
        data["cells"] = _solved_picture(solution)
        data["status"] = "finished"
        data["outcome"] = "puzzle_win"
        data["ended_at"] = now
        data["paused_at"] = None
        elapsed = self._elapsed(data)
        moves = _nonneg(data.get("moves"))
        hints_used = _nonneg(data.get("hints_used"))
        best_times = _normalize_best_times(data.get("best_times"))
        previous = best_times[difficulty]
        record_time = max(MIN_BEST_TIME, elapsed)
        new_best_time = (
            record_time <= MAX_BEST_TIME
            and (previous is None or record_time < previous)
        )
        if new_best_time:
            best_times[difficulty] = record_time
        data["best_times"] = best_times
        data["new_best_time"] = new_best_time
        data["new_best"] = new_best_time
        seq = self._next_seq(data)
        event = {
            "seq": seq, "type": "win", "new_best_time": new_best_time,
            "moves": moves, "elapsed": elapsed, "hints_used": hints_used,
        }
        if type(row) is int and type(col) is int:
            event["row"] = row
            event["col"] = col
        if type(mark) is int and mark in CELL_VALUES:
            event["mark"] = mark
        if via_hint:
            event["via_hint"] = True
        data["last_event"] = event

        name = difficulty_name(difficulty)
        spec = DIFFICULTIES[difficulty]
        best_time = best_times[difficulty]
        time_text = duration_text(elapsed) if elapsed >= 1 else "不到 1 秒（按 1 秒记录）"
        record_line = self._record_line(name, best_time, new_best_time)
        finish_word = "最后一格是提示点亮的" if via_hint else "最后一格落定"
        return Turn(
            f"完成！「{name}」{spec['size']}×{spec['size']}《{entry['title']}》整幅织出来了，"
            f"{finish_word}。用时 {time_text}，共 {moves} 步、提示 {hints_used} 次。"
            f"{record_line}点“再来一局”可以换一幅同档新图，新一局第一步之前还能换难度。",
            "impressed", True, "puzzle_win", generated=True,
        )

    @staticmethod
    def _record_line(name, best_time, new_best_time):
        """One honest sentence about how this win compares with the records."""
        if new_best_time and best_time is not None:
            return f"刷新了「{name}」最佳用时：{format_time(best_time)}！"
        if best_time is not None:
            return f"「{name}」目前最佳用时是 {format_time(best_time)}，本局没有刷新纪录。"
        return f"「{name}」暂时还没有有效的最佳用时纪录。"

    def concede(self, data):
        """End the round voluntarily as ``stopped``; never writes any record."""
        if not isinstance(data, dict) or not self._state_ok(data):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", True, "stopped", generated=True)
        status = _status(data)
        if status == "finished":
            return Turn(
                "这一局数织已经完成啦，点“再来一局”可以继续挑战新的图案。",
                "relaxed", True, "puzzle_win", generated=True,
            )
        if status == "stopped":
            return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)
        data["status"] = "stopped"
        data["outcome"] = "stopped"
        data["new_best"] = False
        data["new_best_time"] = False
        if _number(data.get("started_at")) is not None:
            data["ended_at"] = self._clock_now()
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "stopped"}
        return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)

    def _stopped_facts(self, data):
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        difficulty = data["difficulty"]
        spec = DIFFICULTIES[difficulty]
        cells = data.get("cells")
        marked = 0
        filled = 0
        if _cells_ok(cells, entry["size"]):
            marked = sum(1 for line in cells for value in line if value != CELL_EMPTY)
            filled = sum(1 for line in cells for value in line if value == CELL_FILLED)
        total = entry["size"] * entry["size"]
        fill_target = sum(clue_total(clue) for clue in entry["clues"]["rows"])
        moves = _nonneg(data.get("moves"))
        hints_used = _nonneg(data.get("hints_used"))
        if _number(data.get("started_at")) is None:
            return (
                f"这一局数织先收在这里：「{spec['name']}」{spec['size']}×{spec['size']}《{entry['title']}》，"
                f"还没有开始计时，已标记 {marked}/{total} 格（填色 {filled}/{fill_target}）。"
                "想继续时点“再来一局”，下一局会沿用当前难度并保留各档最佳用时。"
            )
        return (
            f"这一局数织先收在这里：「{spec['name']}」{spec['size']}×{spec['size']}《{entry['title']}》，"
            f"用时 {self._elapsed(data)} 秒、{moves} 步、提示 {hints_used} 次，"
            f"已标记 {marked}/{total} 格（填色 {filled}/{fill_target}）。"
            "想继续时点“再来一局”，下一局会沿用当前难度并保留各档最佳用时。"
        )

    # ------------------------------------------------------------- text/copy
    def opening(self, data):
        """A complete, warm introduction to the current picture and controls."""
        if not isinstance(data, dict) or not self._state_ok(data):
            return Turn(
                "数织开始啦：每一行左边的数字、每一列上边的数字，是这一行/列里连续涂色格子的长度与顺序。"
                "把该涂的格子涂上颜色，画面就织出来了。点格填色、右键或长按标 ×，还能撤销、重来和要提示。",
                "playful", generated=True,
            )
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        difficulty = data["difficulty"]
        spec = DIFFICULTIES[difficulty]
        size = entry["size"]
        best_times = _previous_best_times(data)
        best = best_times[difficulty]
        if best is not None:
            record = (
                f"你在这档已有的最佳用时是 {format_time(best)}，看看这次能不能把它织得更快。"
            )
        else:
            record = "这一档还没有最佳用时，第一幅画就是你的起点。"
        return Turn(
            f"数织开始啦：这一幅是「{spec['name']}」{size}×{size}《{entry['title']}》——{entry['subtitle']}。"
            "规则很简单：每行左边的数字、每列上边的数字，是这一行/列里连续涂色格子的长度与顺序，"
            "数字之间至少要空一格。把该涂的格子都涂上颜色、别涂到不该涂的地方，整幅画就完成了；"
            "打 × 是帮你排除空格的草稿，不强制全部标完，完成时剩下的空格会自动补成 ×。"
            "点格子会按当前模式填色或标 ×，再点同一格可以取消；右键或长按也能快速标 ×；"
            "下方有撤销、重来、提示，卡住了可以要一个提示（会直接点亮一格，也算一步、可撤销）。"
            "第一次落子（包括提示）之后才开始计时并锁定难度；首步前可以换难度，"
            f"点当前难度还能换一道同档新题。{record}",
            "playful", generated=True,
        )

    def instructions(self, data):
        """Detailed rules, protocol and current clues for the companion model."""
        if not isinstance(data, dict) or not self._state_ok(data):
            return (
                "数织 / Nonogram：每行左侧与每列上方的数字，是该行/列中连续涂色格子的长度与顺序，"
                "数字之间至少隔一格空白。玩家把属于图案的格子涂色、把空白格标 ×；"
                "当所有应涂格都涂上且没有涂错时过关，剩余空格会自动显示为 ×。"
                "网页通过 api.move 提交 JSON：{\"action\":\"fill|cross|clear\",\"row\":r,\"col\":c}、"
                "{\"action\":\"undo\"}、{\"action\":\"reset\"}、{\"action\":\"level\",\"value\":\"easy|classic\"}、"
                "{\"action\":\"hint\"}；行列为 0 起始的普通整数。"
                "提示会直接揭示一格（应填色则填色，否则打叉），算一步、可撤销；"
                "第一次有效落子（含提示）才开始计时；每档分别记录最佳用时；"
                "当前状态数据不完整时请提示用户点“再来一局”。"
            )
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        difficulty = data["difficulty"]
        spec = DIFFICULTIES[difficulty]
        size = entry["size"]
        status = _status(data)
        cells = data["cells"]
        marked = sum(1 for line in cells for value in line if value != CELL_EMPTY)
        filled = sum(1 for line in cells for value in line if value == CELL_FILLED)
        total = size * size
        fill_target = sum(clue_total(clue) for clue in entry["clues"]["rows"])
        elapsed = self._elapsed(data)
        moves = _nonneg(data.get("moves"))
        hints_used = _nonneg(data.get("hints_used"))
        best_times = _previous_best_times(data)
        best = best_times[difficulty]
        row_lines = "；".join(
            f"第{r + 1}行：{clue_text(clue)}" for r, clue in enumerate(entry["clues"]["rows"])
        )
        col_lines = "；".join(
            f"第{c + 1}列：{clue_text(clue)}" for c, clue in enumerate(entry["clues"]["cols"])
        )
        best_text = f"最佳用时 {format_time(best)}" if best is not None else "暂无最佳用时"
        state_text = {
            "ready": "尚未开始计时、难度未锁定",
            "playing": "对局进行中、难度已锁定",
            "finished": "已完成",
            "stopped": "已主动结束",
        }.get(status, status)
        return (
            "数织 / Nonogram 是单人逻辑涂色谜题（也支持好友同桌协作，大家共同经营同一块棋盘）。"
            "棋盘是 n×n 的格子；每行左侧的一串数字表示这一行从左到右连续涂色格子的长度，"
            "每列上方的一串数字表示这一列从上到下连续涂色格子的长度；相邻两段之间至少有 1 格空白，"
            "没有数字（显示 0）表示该行/列全空。玩家要综合行列线索推理出哪些格子该涂色、哪些该留白。"
            "单元格取值：0=未标记，1=涂色，2=标 ×。当前格子状态就代表玩家已经标记的结果，"
            "打 × 只是草稿，不要求标满；当所有应涂格子都涂上、且没有任何不该涂的格子被涂色时自动过关，"
            "过关后剩余空格自动变为 × 并展示完整图案。"
            "\n"
            f"当前题目：「{spec['name']}」{size}×{size}《{entry['title']}》（{entry['subtitle']}），"
            f"puzzle_id={entry['id']}，本档第 {next((i for i, e in enumerate(PUZZLE_BANK[difficulty], 1) if e['id'] == entry['id']), 1)}"
            f"/{len(PUZZLE_BANK[difficulty])} 幅。状态：{state_text}；已标记 {marked}/{total} 格"
            f"（其中填色 {filled} 格，目标填色共 {fill_target} 格），已走 {moves} 步，已用提示 {hints_used} 次，"
            f"已完成 {sum(1 for r in range(size) if _filled_line_clue([cells[r][c] for c in range(size)]) == entry['clues']['rows'][r])}"
            f"/{size} 行、"
            f"{sum(1 for c in range(size) if _filled_line_clue([cells[r][c] for r in range(size)]) == entry['clues']['cols'][c])}"
            f"/{size} 列线索；用时 {elapsed} 秒；{best_text}。"
            "\n"
            f"行线索（从上到下，第 1 行起，空格分隔数字）：{row_lines}。"
            f"列线索（从左到右，第 1 列起）：{col_lines}。"
            "这些线索就是全部公开的题面信息；完整答案只保存在后端私有状态里，绝不要声称看到了答案或凭空报出某格结果，"
            "需要揭示单格时可以建议玩家使用提示（提示会按规则揭示一格并算一步），或在聊天里只讲线索推理。"
            "\n"
            "网页操作协议：通过 api.move 提交 JSON：{\"action\":\"fill\",\"row\":r,\"col\":c} 填色（同一格再填一次取消）、"
            "{\"action\":\"cross\",\"row\":r,\"col\":c} 标 ×（同一格再标一次取消）、{\"action\":\"clear\",\"row\":r,\"col\":c} 清空该格、"
            "{\"action\":\"undo\"} 撤销最近一次有效编辑或提示、{\"action\":\"reset\"} 重来本题（清空盘面与计时，保留同题与最佳）、"
            "{\"action\":\"level\",\"value\":\"easy\"|\"classic\"} 在开始前切换难度（选当前档会换一道同档新题）、"
            "{\"action\":\"hint\"} 要一个提示。row/col 必须是 0 起始的普通整数且在棋盘范围内；"
            "fill/cross 可以覆盖另一标记，clear 总是清成空白；非法、越界、额外字段、乱序、已结束后的操作都会被拒绝且不改状态。"
            "提示会从未正确标记的格子中按行优先顺序循环选一格：应涂色就涂上，否则标 ×；提示算一步、计入 hints_used、"
            "可以被 undo 撤销（但提示次数不会退回），也可能直接完成整幅画；已过关或已结束时提示只返回说明。"
            "计时：第一次有效落子（涂色、标 ×、清空已有标记、或提示）时开始；暂停/恢复由房间外壳的 on_pause/on_resume 冻结时间；"
            "完成或主动结束时冻结。只有过关才可能写最佳用时（每档独立，整数秒，最小 1、最大 86400，严格更快才刷新）；"
            "restart 只保留难度、各档最佳用时，并避免同档连续同一幅图；主动结束 outcome=\"stopped\"、不计战绩和最佳，"
            "过关 outcome=\"puzzle_win\"（支持单人、记录与 party 同乐）。"
            "没有 AI 回合：未结束时 next=\"human\"，结束后 next=\"finished\"，ai_delay 为 None；"
            "你不需要也不应该调用 ai_turn，只需在聊天里陪玩、观察线索、讲解推理和鼓励。"
            "public 是严格白名单：game_name、puzzle_id、puzzle_index、puzzle_count、title、subtitle、difficulty、"
            "difficulty_name、size、difficulties、clues、cells、status、finished、outcome、next、moves、hints_used、elapsed、"
            "started_at、started、best_time、best_times、new_best_time、new_best、undo_available、hint_available、last_event、"
            "progress、filled、marked、crossed、total、fill_target、rows_done、cols_done、completed_rows、completed_cols；"
            "游玩中绝不包含 solution、history、paused_at、ended_at、event_seq 等私有字段，过关后 cells 才展示完整图案。"
        )

    def describe_action(self, data, text):
        """Human-readable activity for the shared conversation, e.g. board moves."""
        command = parse_payload(text)
        if command is None:
            return "尝试执行无效的数织操作（已忽略）"
        kind = command[0]
        state = data if isinstance(data, dict) else {}
        status = _status(state)
        difficulty = state.get("difficulty") if state.get("difficulty") in DIFFICULTIES else DEFAULT_DIFFICULTY
        size = DIFFICULTIES[difficulty]["size"]
        entry = entry_for(difficulty, state.get("puzzle_id"))
        if entry is not None:
            size = entry["size"]
        terminal = status in TERMINAL_STATUSES
        if kind == ACTION_LEVEL:
            target = command[1]
            if self._level_locked(state):
                return "尝试在难度锁定后切换难度（没有生效）"
            if target == difficulty:
                return f"换一道「{DIFFICULTIES[target]['name']}」{DIFFICULTIES[target]['size']}×{DIFFICULTIES[target]['size']} 同档新题"
            return f"切换到「{DIFFICULTIES[target]['name']}」{DIFFICULTIES[target]['size']}×{DIFFICULTIES[target]['size']} 难度"
        if kind == ACTION_HINT:
            if terminal:
                return "尝试在结束后要提示（没有生效）"
            return "要了一个提示（会点亮一格，算作一步）"
        if kind == ACTION_UNDO:
            if terminal:
                return "尝试在结束后撤销（没有生效）"
            history = _history(state)
            if not history or not _history_entry_ok(history[-1], size):
                return "尝试撤销（没有可撤销的步骤）"
            return "撤销上一步"
        if kind == ACTION_RESET:
            if terminal:
                return "尝试在结束后重来（没有生效）"
            return "重来本题（清空盘面与计时）"
        row, col = command[1], command[2]
        label = {ACTION_FILL: "涂色", ACTION_CROSS: "标 ×", ACTION_CLEAR: "清空"}[kind]
        if not (0 <= row < size and 0 <= col < size):
            return f"尝试在越界位置（第 {row + 1} 行第 {col + 1} 列）{label}（没有生效）"
        where = f"第 {row + 1} 行第 {col + 1} 列"
        if terminal:
            return f"尝试在结束后{label}{where}（没有生效）"
        if kind == ACTION_CLEAR:
            return f"清空{where}"
        return f"在{where}{label}"

    def scene_details(self, view):
        """Committed facts for the chat/companion scene, derived from public data."""
        if not isinstance(view, dict):
            return None
        difficulty = resolve_difficulty(view.get("difficulty"))
        spec = DIFFICULTIES[difficulty]
        size = view.get("size") if type(view.get("size")) is int and 1 <= view.get("size") <= MAX_SOLVER_SIZE else spec["size"]
        title = view.get("title") if type(view.get("title")) is str and view.get("title").strip() else "数织"
        title = title.strip()[:24]
        status = view.get("status") if view.get("status") in STATUSES else "unknown"
        outcome = view.get("outcome") if isinstance(view.get("outcome"), str) else ""
        moves = _nonneg(view.get("moves"))
        hints_used = _nonneg(view.get("hints_used"))
        elapsed = _nonneg(view.get("elapsed"))
        progress = view.get("progress") if isinstance(view.get("progress"), dict) else {}

        def _pint(key, default=0):
            value = progress.get(key)
            return value if type(value) is int and value >= 0 else default

        total = _pint("total", size * size)
        marked = _pint("marked", min(_nonneg(view.get("marked")), total))
        filled = _pint("filled", min(_nonneg(view.get("filled")), total))
        fill_target = _pint("fill_target", 0)
        completed_rows = _pint("completed_rows", 0)
        completed_cols = _pint("completed_cols", 0)
        best_times = _previous_best_times(view)
        scalar = view.get("best_time")
        if _valid_best_time(scalar):
            best_times[difficulty] = scalar
        best_time = best_times[difficulty]
        new_best_time = status == "finished" and view.get("new_best_time") is True and best_time is not None
        last_event = view.get("last_event") if isinstance(view.get("last_event"), dict) else {}
        last_action = _event_summary(last_event, size)
        if last_action == "尚未开始":
            last_action = ""

        name = spec["name"]
        head = f"数织（「{name}」{size}×{size}《{title}》）"
        if status == "finished":
            summary = (
                f"{head}：已完成！已标记 {marked}/{total} 格（填色 {filled}/{fill_target}），"
                f"用时 {duration_text(elapsed)}、{moves} 步、提示 {hints_used} 次。"
            )
            if new_best_time and best_time is not None:
                summary += f"刷新了「{name}」最佳用时 {format_time(best_time)}。"
            elif best_time is not None:
                summary += f"「{name}」最佳用时仍是 {format_time(best_time)}，本局没有刷新。"
        elif status == "stopped":
            summary = (
                f"{head}：已主动结束本局，已标记 {marked}/{total} 格，用时 {duration_text(elapsed)}、"
                f"{moves} 步、提示 {hints_used} 次。"
            )
        elif status == "ready":
            summary = (
                f"{head}：尚未开始计时，已标记 {marked}/{total} 格；第一步落下或要提示后开始计时。"
            )
        else:
            summary = (
                f"{head}：已标记 {marked}/{total} 格（填色 {filled}/{fill_target}），"
                f"用时 {duration_text(elapsed)}、{moves} 步、提示 {hints_used} 次。"
            )
        if status in ("ready", "playing") and last_action:
            summary += f"最近动作：{last_action}。"
        return {
            "game": "数织",
            "summary": summary,
            "progress": f"{marked}/{total}",
            "progress_count": marked,
            "total": total,
            "filled": filled,
            "fill_target": fill_target,
            "completed_rows": completed_rows,
            "completed_cols": completed_cols,
            "size": size,
            "difficulty": difficulty,
            "difficulty_name": name,
            "puzzle_id": view.get("puzzle_id") if type(view.get("puzzle_id")) is str else "",
            "title": title,
            "moves": moves,
            "hints_used": hints_used,
            "elapsed": elapsed,
            "status": status,
            "outcome": outcome,
            "best_time": best_time,
            "new_best_time": new_best_time,
            "last_action": last_action,
        }

    # ----------------------------------------------------------------- helpers
    def _clock_now(self):
        """Current wall time from the injected clock; never propagates errors."""
        try:
            value = _number(self._clock())
        except Exception:  # noqa: BLE001 - a broken clock must not crash a move
            value = None
        return value if value is not None else _now()

    def _elapsed(self, data):
        if not isinstance(data, dict):
            return 0
        started_at = _number(data.get("started_at"))
        if started_at is None:
            return 0
        paused_at = _number(data.get("paused_at"))
        ended_at = _number(data.get("ended_at"))
        if paused_at is not None and paused_at >= started_at:
            # A live pause marker is the cutoff: elapsed stays frozen while the
            # room is paused and even if the round ends before a resume arrives.
            cutoff = paused_at
        elif ended_at is not None:
            cutoff = ended_at
        elif _status(data) in TERMINAL_STATUSES:
            cutoff = started_at
        else:
            cutoff = self._clock_now()
        try:
            return max(0, int(cutoff - started_at))
        except (TypeError, ValueError, OverflowError):
            return 0

    @staticmethod
    def _event_seq(data):
        return _nonneg(data.get("event_seq")) if isinstance(data, dict) else 0

    @staticmethod
    def _next_seq(data):
        seq = NonogramGame._event_seq(data) + 1
        data["event_seq"] = seq
        return seq

    def _state_ok(self, data):
        """Structural check of the private state; never raises on junk input."""
        if not isinstance(data, dict):
            return False
        difficulty = data.get("difficulty")
        if type(difficulty) is not str or difficulty not in DIFFICULTIES:
            return False
        puzzle_id = data.get("puzzle_id")
        entry = _ENTRY_BY_ID.get(puzzle_id) if type(puzzle_id) is str else None
        if entry is None or entry["difficulty"] != difficulty:
            return False
        size = entry["size"]
        stored_size = data.get("size")
        if stored_size is not None and (type(stored_size) is not int or stored_size != size):
            return False
        if "solution" in data and not _same_grid(data.get("solution"), entry["solution"]):
            return False
        if "clues" in data and not _same_clues(data.get("clues"), entry["clues"], size):
            return False
        if "title" in data and data.get("title") != entry["title"]:
            return False
        if not _cells_ok(data.get("cells"), size):
            return False
        status = data.get("status")
        if status is not None and status not in STATUSES:
            return False
        for key in ("moves", "hints_used", "event_seq"):
            value = data.get(key)
            if value is not None and (type(value) is not int or value < 0):
                return False
        for key in ("started_at", "ended_at", "paused_at"):
            value = data.get(key)
            if value is not None and not _is_timestamp(value):
                return False
        history = data.get("history")
        if history is not None:
            if not isinstance(history, list) or len(history) > MAX_HISTORY:
                return False
            if any(not _history_entry_ok(item, size) for item in history):
                return False
        return True


__all__ = [
    "NONOGRAM_KEYS", "DIFFICULTIES", "DIFFICULTY_ORDER", "DIFFICULTY_IDS", "DEFAULT_DIFFICULTY",
    "STATUSES", "TERMINAL_STATUSES", "EVENT_TYPES", "OUTCOMES", "ACTIONS", "MODE_FILL", "MODE_CROSS",
    "CELL_EMPTY", "CELL_FILLED", "CELL_CROSSED", "MAX_HISTORY", "MAX_PAYLOAD",
    "MIN_BEST_TIME", "MAX_BEST_TIME", "MAX_SOLVER_SIZE", "PUBLIC_KEYS", "PRIVATE_KEYS",
    "PUZZLE_BANK", "NonogramGame", "line_clue", "clue_total", "clue_text", "line_patterns",
    "solve_clues", "count_solutions", "validate_bank", "parse_payload", "entry_for",
    "difficulty_name", "resolve_difficulty", "format_time", "duration_text", "size_for",
]
