"""Server-side rules for 连连看 (Link Match), a tile-pair connection puzzle.

The board is a fully filled rectangle of paired glyphs.  Two tiles can be
removed together when they carry the *same* symbol and there is an orthogonal
polyline between them with at most two turns whose intermediate cells are all
empty.  The path may leave the board and travel through the one-cell empty
ring around it (rows ``-1`` / ``rows`` and columns ``-1`` / ``cols``).  A
player only ever submits tiny JSON commands; all geometry, shuffling, timing
and records stay on the server.

Two difficulties are offered, each keeping its own best time::

    easy     轻松   6×6   36 tiles = 18 pairs, 9 symbols × 4 copies
    classic  经典   8×8   64 tiles = 32 pairs, 16 symbols × 4 copies (default)

Every symbol appears an even number of times, so the whole board can always be
cleared.  The layout is produced with the injected ``rng`` only.

Commands (``advance``) -- strict whitelist, no malformed payload changes state::

    {"action": "pick", "row": 2, "col": 3}   # or {"row": 2, "col": 3}
    {"action": "shuffle"}                    # manual reshuffle of remaining tiles
    {"action": "hint"}                       # same as Game.hint(data)
    {"action": "level", "value": "easy" | "classic"}   # before the first pick

``row`` / ``col`` are 0-based plain integers (booleans, floats, numeric
strings, extra keys, unknown actions, bad JSON, out-of-range or already empty
cells are rejected without touching rule state or consuming randomness).

Pick semantics:

* nothing selected -> the clicked tile becomes ``selected``;
* the same tile again -> selection is cancelled;
* a different tile -> it is a pair attempt and ``moves`` grows by one:
    - different symbols -> not removed, the newly clicked tile becomes selected;
    - same symbol but no <=2-turn path -> not removed, the newly clicked tile
      becomes selected (``last_event.reason == "blocked"``);
    - same symbol and a valid path -> both tiles are removed, ``moves`` grows
      by one and ``last_event`` carries ``coordinates``, ``symbol``, ``path``
      and ``turns``.

``moves`` counts pair attempts (the second tile of an attempt); selecting the
first tile, cancelling, hinting and shuffling do not count.  ``matched_pairs``
counts removed pairs, ``pairs_left`` is the number of pairs still on the board
and ``remaining`` the number of tiles.

Paths returned to the client use 0-based board coordinates and include both
endpoints: ``[[row, col], ...]``.  Corners (and only corners) may sit on the
outer ring, i.e. a coordinate may be ``-1`` or equal to ``rows`` / ``cols``;
the number of turns is ``len(path) - 2`` (also returned as ``turns``).

Deadlocks never trap the player.  After every successful removal the server
checks whether any connectable pair is left; if not, the remaining symbols are
permuted among the same occupied cells until a pair exists (bounded number of
``rng.shuffle`` attempts, followed by a deterministic construction that puts
a matching pair on two topmost-in-their-column tiles, which is always
connectable through the top border).  ``auto_shuffle_count`` records these
automatic reshuffles and ``last_event.type == "auto_shuffle"`` still carries
the removal's ``path`` / ``coordinates`` so the client can animate both the
match and the shuffle.  The manual ``shuffle`` command does the same shuffle
and guarantees at least one connectable pair, counting ``shuffle_count``.

Timer and records:

* ``started_at`` is set by the first legal pick (never by a hint, a shuffle or
  a level switch); ``elapsed`` is whole seconds from ``started_at`` to now.
* ``on_pause`` records ``paused_at`` and freezes ``elapsed``; ``on_resume``
  adds the paused span to ``started_at`` and clears the marker.
* Only a win may write ``best_times[difficulty]`` (whole seconds in
  ``[1, 86400]``; a longer or clock-anomalous round is recorded as 86400 so
  the persisted record always stays inside the valid range).  ``new_best``
  marks a strictly faster first/best clear.  Both difficulties are stored in
  ``best_times`` (``{"easy": None|int, "classic": None|int}``).
* ``concede`` sets ``status = "stopped"`` and ``outcome = "stopped"``.
* Clearing every pair sets ``status = "won"`` and outcome ``puzzle_win``.

Corrupt saves are tolerated: ``_is_timestamp`` accepts arbitrary Python ints
without calling ``math.isfinite`` (so ``10 ** 400`` cannot raise
``OverflowError``), and timestamp arithmetic goes through
``_timestamp_float`` which treats values that overflow a float as unusable
markers (ignored for elapsed/pause maths, sanitised to ``None`` in the public
view, and replaced by the next legal pick when it is ``started_at``).

``restart`` / ``again`` reads only already-public values from ``previous_view``:
a plain, known ``difficulty`` id and a range-checked ``best_times`` mapping
are carried over; ``grid`` is read *only* to make sure the new deal is not
identical to the last board and is never copied into rule state.  Everything
else (counters, status, records, selected, hint, ...) is recomputed.

The browser only receives :meth:`LinkMatchGame.public`, an explicit allowlist
of state with fresh copies for every nested list / mapping.
"""

import json
import math
import random
import time

from .game_api import PUZZLE_GAMES, Game, Turn

# ----------------------------------------------------------------- constants
DIFFICULTIES = {
    "easy": {"id": "easy", "name": "轻松", "rows": 6, "cols": 6, "symbols": 9, "copies": 4},
    "classic": {"id": "classic", "name": "经典", "rows": 8, "cols": 8, "symbols": 16, "copies": 4},
}
DIFFICULTY_ORDER = ("easy", "classic")
DIFFICULTY_IDS = DIFFICULTY_ORDER
DEFAULT_DIFFICULTY = "classic"

# Kept for callers that reason about the default (classic) board.
ROWS = DIFFICULTIES[DEFAULT_DIFFICULTY]["rows"]
COLS = DIFFICULTIES[DEFAULT_DIFFICULTY]["cols"]
TOTAL_CARDS = ROWS * COLS
TOTAL_PAIRS = TOTAL_CARDS // 2

# 16 common, clearly distinguishable characters; no rare glyphs, no emoji
# whose colour/width differs between Windows and phones.
SYMBOLS = ("春", "夏", "秋", "冬", "梅", "兰", "竹", "菊",
           "松", "鹤", "月", "星", "风", "雪", "云", "山")
SYMBOL_SET = frozenset(SYMBOLS)

MIN_BEST_TIME = 1
MAX_BEST_TIME = 24 * 60 * 60

STATUSES = ("playing", "won", "stopped")
EVENT_TYPES = frozenset({
    "start", "select", "deselect", "mismatch", "remove", "auto_shuffle", "win",
    "shuffle", "hint", "level", "stopped",
})

MAX_PAYLOAD = 320
MAX_SHUFFLE_ATTEMPTS = 60
MAX_DEAL_ATTEMPTS = 24
RESTART_ATTEMPTS = 6

COMMAND_ACTIONS = frozenset({"pick", "shuffle", "hint"})
PICK_KEYS = frozenset({"action", "row", "col"})
SIMPLE_KEYS = frozenset({"action"})
LEVEL_KEYS = frozenset({"action", "value"})


# ------------------------------------------------------------------- helpers
def _now():
    return time.time()


def _is_timestamp(value):
    """A non-boolean epoch-seconds value (old saves may lack it).

    Integers are accepted as-is: Python ints are unbounded, and calling
    ``math.isfinite`` on something like ``10 ** 400`` raises ``OverflowError``,
    which a corrupt save must never trigger.  Floats still have to be finite
    (``nan`` / ``inf`` are not usable timestamps).  Consumers that need
    arithmetic go through :func:`_timestamp_float`, which turns an integer too
    large for a float into ``None`` instead of raising.
    """
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _timestamp_float(value):
    """Return *value* as a finite float for arithmetic, or ``None``.

    Non-timestamps and huge integers that overflow ``float`` are unusable;
    callers treat ``None`` as "ignore this corrupt marker" so that public
    views, pause/resume hooks and elapsed-time maths never raise.
    """
    if not _is_timestamp(value):
        return None
    if isinstance(value, float):
        return value
    try:
        return float(value)
    except (OverflowError, ValueError):
        return None


def _filled(cell):
    """True for a tile (anything that is not an explicit empty cell)."""
    if cell is None or cell is False:
        return False
    if isinstance(cell, (int, float)) and cell == 0:
        return False
    if isinstance(cell, str) and cell == "":
        return False
    return True


def _is_plain_int(value):
    return type(value) is int


def position(row, col):
    """Human-readable, one-based position for 0-based board coordinates."""
    return f"第 {row + 1} 行第 {col + 1} 列"


def _coords(value):
    """Return ``(row, col)`` for a 2-item list/tuple of plain ints, else None."""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    row, col = value[0], value[1]
    if not _is_plain_int(row) or not _is_plain_int(col):
        return None
    return row, col


def _grid_shape(grid):
    """Return ``(rows, cols)`` for a non-empty rectangular list-of-rows grid."""
    if not isinstance(grid, (list, tuple)) or not grid:
        return None
    first = grid[0]
    if not isinstance(first, (list, tuple)):
        return None
    cols = len(first)
    if cols <= 0:
        return None
    for row in grid:
        if not isinstance(row, (list, tuple)) or len(row) != cols:
            return None
    return len(grid), cols


# ------------------------------------------------------------ path algorithm
def _as_padded(grid):
    """Map *grid* to ``(rows, cols, occupied)`` in one-cell padded coordinates.

    Padded coordinates are board ``(row + 1, col + 1)``; the outer ring
    (padded index ``0`` and ``rows + 1`` / ``cols + 1``) is always empty.
    """
    shape = _grid_shape(grid)
    if shape is None:
        return None
    rows, cols = shape
    occupied = set()
    for r, row in enumerate(grid):
        for c, cell in enumerate(row):
            if _filled(cell):
                occupied.add((r + 1, c + 1))
    return rows, cols, occupied


def _direction(p, q):
    if p[0] == q[0]:
        return 0, (1 if q[1] > p[1] else -1)
    return (1 if q[0] > p[0] else -1), 0


def turn_count(points):
    """Number of direction changes of a valid orthogonal polyline."""
    if not isinstance(points, (list, tuple)):
        return 0
    cleaned = []
    for item in points:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return 0
        point = (item[0], item[1])
        if not cleaned or cleaned[-1] != point:
            cleaned.append(point)
    turns = 0
    previous = None
    for start, end in zip(cleaned, cleaned[1:]):
        if start[0] != end[0] and start[1] != end[1]:
            return 0
        direction = _direction(start, end)
        if previous is not None and direction != previous:
            turns += 1
        previous = direction
    return turns


def _resolve_path(start, target, rows, cols, occupied):
    """Shortest-turn orthogonal path between two occupied padded cells.

    Returns a list of padded points, or ``None``.  Candidates are tried in a
    deterministic order: straight line, both one-corner shapes, then every
    H-V-H and V-H-V two-corner shape (including routes on the outer ring).
    Among paths with the fewest turns the shortest one wins.
    """
    sr, sc = start
    tr, tc = target
    if start == target or start not in occupied or target not in occupied:
        return None

    def free(cell):
        return cell not in occupied

    def clear(p, q):
        """Strictly-between cells of the straight segment are all empty."""
        if p[0] == q[0]:
            lo, hi = sorted((p[1], q[1]))
            return all((p[0], col) not in occupied for col in range(lo + 1, hi))
        if p[1] == q[1]:
            lo, hi = sorted((p[0], q[0]))
            return all((row, p[1]) not in occupied for row in range(lo + 1, hi))
        return False

    def length(points):
        return sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(points, points[1:]))

    candidates = []

    def offer(points, order):
        cleaned = []
        for point in points:
            if not cleaned or cleaned[-1] != point:
                cleaned.append(point)
        if len(cleaned) < 2:
            return
        turns = turn_count(cleaned)
        if turns > 2:
            return
        candidates.append((turns, length(cleaned), order, cleaned))

    order = 0
    # 0 turns: a straight line between the endpoints.
    if (sr == tr or sc == tc) and clear(start, target):
        offer([start, target], order)
    order += 1
    # 1 turn: the two possible corners.  They must be empty cells.
    for corner in ((sr, tc), (tr, sc)):
        if free(corner) and clear(start, corner) and clear(corner, target):
            offer([start, corner, target], order)
        order += 1
    # 2 turns, horizontal first: start -> (sr, k) -> (tr, k) -> target.
    for k in range(0, cols + 2):
        first, second = (sr, k), (tr, k)
        if free(first) and free(second) and clear(start, first) and clear(first, second) and clear(second, target):
            offer([start, first, second, target], order)
        order += 1
    # 2 turns, vertical first: start -> (k, sc) -> (k, tc) -> target.
    for k in range(0, rows + 2):
        first, second = (k, sc), (k, tc)
        if free(first) and free(second) and clear(start, first) and clear(first, second) and clear(second, target):
            offer([start, first, second, target], order)
        order += 1

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return candidates[0][3]


def path(a, b, grid):
    """Find a <=2-turn orthogonal path between two occupied cells.

    ``a`` and ``b`` are ``(row, col)`` 0-based cells of *grid*; empty cells are
    ``0`` / ``None`` / ``""`` and anything else counts as a tile.  The function
    checks geometry only -- whether both tiles carry the same symbol is the
    caller's concern.

    Returns the waypoint list ``[(row, col), ...]`` in 0-based board
    coordinates, endpoints included, or ``None`` when no path with at most two
    turns exists.  Interior waypoints are corners; corners may lie on the
    outer ring (a coordinate of ``-1`` or ``rows`` / ``cols``).  The number of
    turns is ``len(result) - 2`` (see :func:`turn_count`).  Invalid input
    (ragged grid, out-of-bounds or empty endpoints, equal endpoints, non-int
    coordinates) returns ``None`` instead of raising.
    """
    grid_info = _as_padded(grid)
    if grid_info is None:
        return None
    rows, cols, occupied = grid_info
    start = _coords(a)
    target = _coords(b)
    if start is None or target is None:
        return None
    if not (0 <= start[0] < rows and 0 <= start[1] < cols
            and 0 <= target[0] < rows and 0 <= target[1] < cols):
        return None
    if start == target:
        return None
    padded = _resolve_path((start[0] + 1, start[1] + 1), (target[0] + 1, target[1] + 1),
                           rows, cols, occupied)
    if padded is None:
        return None
    return [(row - 1, col - 1) for row, col in padded]


# --------------------------------------------------------- pair enumeration
def _iter_connectable(grid):
    """Yield every connectable same-symbol pair as a small public-style dict."""
    shape = _grid_shape(grid)
    if shape is None:
        return
    rows, cols = shape
    groups = {}
    for r in range(rows):
        row = grid[r]
        for c in range(cols):
            cell = row[c]
            if _filled(cell):
                groups.setdefault(cell, []).append((r, c))
    for symbol in sorted(groups, key=str):
        cells = groups[symbol]
        for i in range(len(cells)):
            for j in range(i + 1, len(cells)):
                points = path(cells[i], cells[j], grid)
                if points is None:
                    continue
                turns = turn_count(points)
                yield {"coordinates": [cells[i], cells[j]], "symbol": symbol,
                       "path": points, "turns": turns}


def find_pairs(grid):
    """All currently connectable same-symbol pairs, in deterministic order."""
    pairs = list(_iter_connectable(grid))
    pairs.sort(key=lambda item: (item["coordinates"][0][0], item["coordinates"][0][1],
                                 item["coordinates"][1][0], item["coordinates"][1][1],
                                 str(item["symbol"])))
    return pairs


def has_connectable_pair(grid):
    """True when at least one same-symbol pair can be connected right now."""
    return next(_iter_connectable(grid), None) is not None


# -------------------------------------------------------- boards and shuffles
def resolve_difficulty(value):
    """Return a known difficulty id; missing/unknown values mean classic."""
    return value if type(value) is str and value in DIFFICULTIES else DEFAULT_DIFFICULTY


def difficulty_name(value=DEFAULT_DIFFICULTY):
    return DIFFICULTIES[resolve_difficulty(value)]["name"]


def spec_for(difficulty=DEFAULT_DIFFICULTY):
    return DIFFICULTIES[resolve_difficulty(difficulty)]


def _coerce_rng(rng):
    """Use the injected rng when it can shuffle; otherwise the stdlib module."""
    return rng if callable(getattr(rng, "shuffle", None)) else random


def _occupied_positions(grid):
    return [(r, c) for r, row in enumerate(grid) for c, cell in enumerate(row) if _filled(cell)]


def _symbol_pool(difficulty):
    spec = DIFFICULTIES[resolve_difficulty(difficulty)]
    return [symbol for symbol in SYMBOLS[:spec["symbols"]] for _ in range(spec["copies"])]


def _guaranteed_slots(grid):
    """Pick two occupied cells that are *always* connectable via the border.

    Two tiles that are the topmost occupied cells of two different columns can
    both reach the empty top border row; going up, across and down uses at most
    two turns and never crosses a third tile.  If every tile lives in one
    column, the top two tiles in that column are joined by a straight vertical
    gap.  The layout is only valid when at least two tiles remain.
    """
    cells = _occupied_positions(grid)
    columns = sorted({col for _, col in cells})
    if len(columns) >= 2:
        first = min((r, c) for r, c in cells if c == columns[0])
        second = min((r, c) for r, c in cells if c == columns[1])
        return (first, second) if first <= second else (second, first)
    ordered = sorted(cells)
    return ordered[0], ordered[1]


def _guaranteed_layout(grid, rng):
    """Deterministically rebuild *grid* so one connectable pair is certain.

    Symbol counts are preserved: a symbol that already sits on the first
    guaranteed slot is placed on both slots, and every remaining symbol in the
    multiset is dealt (with ``rng.shuffle``) onto the remaining occupied cells.
    """
    cells = _occupied_positions(grid)
    if len(cells) < 2:
        return grid
    first, second = _guaranteed_slots(grid)
    symbol = grid[first[0]][first[1]]
    pool = [grid[r][c] for r, c in cells]
    pool.remove(symbol)
    pool.remove(symbol)
    rng = _coerce_rng(rng)
    rng.shuffle(pool)
    others = [cell for cell in cells if cell not in (first, second)]
    for (r, c), value in zip(others, pool):
        grid[r][c] = value
    grid[first[0]][first[1]] = symbol
    grid[second[0]][second[1]] = symbol
    return grid


def _shuffle_until_playable(grid, rng, attempts=MAX_SHUFFLE_ATTEMPTS):
    """Permute symbols among occupied cells; guarantee >=1 connectable pair.

    Returns the number of occupied cells whose symbol changed.  Counts and
    occupied positions are preserved.  A bounded number of rng shuffles is
    tried first; if none yields a connectable pair (hostile or unlucky rng),
    :func:`_guaranteed_layout` builds one deterministically.
    """
    cells = _occupied_positions(grid)
    if len(cells) < 2:
        return 0
    before = {cell: grid[cell[0]][cell[1]] for cell in cells}
    values = [before[cell] for cell in cells]
    rng = _coerce_rng(rng)
    found = False
    for _ in range(max(0, attempts)):
        rng.shuffle(values)
        for (r, c), value in zip(cells, values):
            grid[r][c] = value
        if has_connectable_pair(grid):
            found = True
            break
    if not found:
        _guaranteed_layout(grid, rng)
    return sum(1 for cell in cells if grid[cell[0]][cell[1]] != before[cell])


def _deal(difficulty, rng):
    """Deal a fresh, fully filled playable board using only *rng*."""
    spec = DIFFICULTIES[resolve_difficulty(difficulty)]
    rows, cols = spec["rows"], spec["cols"]
    pool = _symbol_pool(difficulty)
    rng = _coerce_rng(rng)
    grid = None
    for _ in range(MAX_DEAL_ATTEMPTS):
        rng.shuffle(pool)
        grid = [pool[r * cols:(r + 1) * cols] for r in range(rows)]
        if has_connectable_pair(grid):
            return grid
    # Unreachable with an honest rng; a deterministic fallback still deals a
    # full board that has at least one connectable pair.
    if grid is None:
        grid = [pool[r * cols:(r + 1) * cols] for r in range(rows)]
    return _guaranteed_layout(grid, rng)


def _same_board(left, right):
    if not isinstance(left, list) or not isinstance(right, list) or len(left) != len(right):
        return False
    for row_a, row_b in zip(left, right):
        if not isinstance(row_b, list) or len(row_a) != len(row_b):
            return False
        if list(row_a) != row_b:
            return False
    return True


# ------------------------------------------------------------- payload parsing
def _load_payload(text):
    if isinstance(text, dict):
        return text
    if isinstance(text, str):
        raw = text.strip()
        if not raw or len(raw) > MAX_PAYLOAD:
            return None
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError):
            return None
        return payload if isinstance(payload, dict) else None
    return None


def parse_move(text, rows=ROWS, cols=COLS):
    """Parse a pick / shuffle / hint payload into a clean dictionary.

    Accepted shapes, with no extra keys::

        {"action": "pick", "row": 0..rows-1, "col": 0..cols-1}
        {"row": 0..rows-1, "col": 0..cols-1}        # action defaults to pick
        {"action": "shuffle"}
        {"action": "hint"}

    *text* may be a JSON string or an already-decoded dict.  Booleans, floats,
    numeric strings, out-of-range coordinates, trailing text, unknown actions
    and extra fields all return ``None`` without raising.
    """
    payload = _load_payload(text)
    if payload is None:
        return None
    if not isinstance(rows, int) or not isinstance(cols, int) or rows <= 0 or cols <= 0:
        return None
    keys = set(payload)
    if "action" in payload:
        action = payload["action"]
        if type(action) is not str:
            return None
    elif "row" in payload or "col" in payload:
        action = "pick"
    else:
        return None

    if action == "pick":
        if not keys.issubset(PICK_KEYS) or "row" not in payload or "col" not in payload:
            return None
        row, col = payload["row"], payload["col"]
        if not _is_plain_int(row) or not _is_plain_int(col):
            return None
        if not (0 <= row < rows and 0 <= col < cols):
            return None
        return {"action": "pick", "row": row, "col": col}
    if action in ("shuffle", "hint"):
        if keys != SIMPLE_KEYS:
            return None
        return {"action": action}
    return None


def parse_level(text):
    """Parse ``{"action": "level", "value": "easy" | "classic"}`` only."""
    payload = _load_payload(text)
    if payload is None or set(payload) != LEVEL_KEYS:
        return None
    action = payload.get("action")
    value = payload.get("value")
    if type(action) is not str or action != "level":
        return None
    if type(value) is not str or value not in DIFFICULTIES:
        return None
    return value


# ------------------------------------------------------------------ records
def _valid_best_time(value):
    """A recorded best time is a plain (non-bool) positive integer in range."""
    return type(value) is int and MIN_BEST_TIME <= value <= MAX_BEST_TIME


def _normalize_best_times(raw):
    """Copy valid per-difficulty records into a complete two-key mapping."""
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


def _previous_best_times(previous_view):
    """Read nothing but a range-checked ``best_times`` mapping."""
    if not isinstance(previous_view, dict):
        return _normalize_best_times(None)
    return _normalize_best_times(previous_view.get("best_times"))


def _previous_grid(previous_view):
    """Return a sanitized copy of the previous grid, used only for comparison.

    This is never copied into rule state; ``restart`` only asks "is my freshly
    dealt board identical to the last one?".
    """
    if not isinstance(previous_view, dict):
        return None
    grid = previous_view.get("grid")
    if not isinstance(grid, list) or not grid or len(grid) > 32:
        return None
    first = grid[0]
    if not isinstance(first, list) or not 0 < len(first) <= 32:
        return None
    cols = len(first)
    cleaned = []
    for row in grid:
        if not isinstance(row, list) or len(row) != cols:
            return None
        clean_row = []
        for cell in row:
            if type(cell) is int and cell == 0:
                clean_row.append(0)
            elif type(cell) is str:
                clean_row.append(cell)
            else:
                return None
        cleaned.append(clean_row)
    return cleaned


# ----------------------------------------------------------- public-view copy
def _public_grid(raw, rows, cols):
    """Tolerant, sanitized grid copy: only known symbols survive as tiles."""
    grid = []
    for r in range(rows):
        source = raw[r] if isinstance(raw, list) and r < len(raw) and isinstance(raw[r], list) else []
        row = []
        for c in range(cols):
            cell = source[c] if c < len(source) else 0
            row.append(cell if type(cell) is str and cell in SYMBOL_SET else 0)
        grid.append(row)
    return grid


def _count_tiles(grid):
    return sum(1 for row in grid for cell in row if cell != 0)


def _point_view(value, rows, cols, allow_border=False):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    row, col = value[0], value[1]
    if not _is_plain_int(row) or not _is_plain_int(col):
        return None
    low_row, high_row = (-1, rows) if allow_border else (0, rows - 1)
    low_col, high_col = (-1, cols) if allow_border else (0, cols - 1)
    if not (low_row <= row <= high_row and low_col <= col <= high_col):
        return None
    return [row, col]


def _points_view(value, rows, cols, allow_border=False):
    if not isinstance(value, (list, tuple)):
        return None
    result = []
    for item in value:
        point = _point_view(item, rows, cols, allow_border)
        if point is None:
            return None
        result.append(point)
    return result


def _event_view(event, rows, cols):
    """Explicit allowlist copy of ``last_event``."""
    if not isinstance(event, dict):
        return {"seq": 0, "type": "start"}
    seq = event.get("seq")
    kind = event.get("type")
    view = {
        "seq": seq if _is_plain_int(seq) and seq >= 0 else 0,
        "type": kind if type(kind) is str and kind in EVENT_TYPES else "start",
    }
    coordinates = _points_view(event.get("coordinates"), rows, cols)
    if coordinates:
        view["coordinates"] = coordinates
    path_points = _points_view(event.get("path"), rows, cols, allow_border=True)
    if path_points:
        view["path"] = path_points
    turns = event.get("turns")
    if _is_plain_int(turns) and 0 <= turns <= 2:
        view["turns"] = turns
    symbol = event.get("symbol")
    if type(symbol) is str and symbol in SYMBOL_SET:
        view["symbol"] = symbol
    symbols = event.get("symbols")
    if (isinstance(symbols, list) and len(symbols) <= 2
            and all(type(item) is str and item in SYMBOL_SET for item in symbols)):
        view["symbols"] = list(symbols)
    reason = event.get("reason")
    if reason in ("different", "blocked"):
        view["reason"] = reason
    if "new_best" in event:
        view["new_best"] = event.get("new_best") is True
    for key in ("shuffle_count", "auto_shuffle_count", "moved"):
        value = event.get(key)
        if _is_plain_int(value) and value >= 0:
            view[key] = value
    if type(event.get("difficulty")) is str and event["difficulty"] in DIFFICULTIES:
        view["difficulty"] = event["difficulty"]
    return view


def _selected_view(selected, rows, cols):
    if not isinstance(selected, dict) or set(selected) != {"row", "col"}:
        return None
    row, col = selected.get("row"), selected.get("col")
    if not _is_plain_int(row) or not _is_plain_int(col):
        return None
    if not (0 <= row < rows and 0 <= col < cols):
        return None
    return {"row": row, "col": col}


def _hint_view(hint, rows, cols):
    if not isinstance(hint, dict):
        return None
    coordinates = _points_view(hint.get("coordinates"), rows, cols)
    symbol = hint.get("symbol")
    text = hint.get("text")
    if not coordinates or len(coordinates) != 2 or coordinates[0] == coordinates[1]:
        return None
    if type(symbol) is not str or symbol not in SYMBOL_SET:
        return None
    if type(text) is not str:
        return None
    return {"coordinates": coordinates, "symbol": symbol, "text": text}


def _view_int(view, key, default):
    value = view.get(key)
    if type(value) is int:
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return default


# -------------------------------------------------------------------- game
class LinkMatchGame(Game):
    name = "连连看"
    short_name = "连连看"
    aliases = ("连连看", "link", "linkmatch", "link match", "配对消消乐", "消消看", "link game")
    description = "点两张相同的图案，用不超过两个转角的空路把它们连起来消掉；全部消完就过关。"
    icon = "连"
    category = PUZZLE_GAMES
    web_script = "games/link-match.js"
    duration = "2–8 分钟"
    quick_messages = (
        ("给点提示", "我现在有点卡住了，帮我找一对现在能连的牌吧，只聊思路，别直接替我点。"),
        ("夸夸我", "夸夸我刚才的连消表现吧。"),
        ("慢慢来", "我想慢慢玩这一局，不着急，你陪我看着就好。"),
        ("怎么玩", "用一两句话再讲讲连连看的规则和连消小技巧吧。"),
    )

    def __init__(self, clock=None):
        # Tests may inject a deterministic clock; rule state stays JSON-only.
        self._clock = clock if callable(clock) else _now

    # ------------------------------------------------------------ lifecycle
    def start(self, config, rng):
        return self.restart(config, rng, {})

    def restart(self, config, rng, previous_view):
        """Start a fresh round, keeping only safe records from the last view.

        Read from *previous_view*: a plain known ``difficulty`` id, a
        range-checked ``best_times`` mapping and -- only to avoid dealing the
        exact same board again -- a sanitized ``grid`` copy for comparison.
        Every other field (counters, status, selected, hint, ...) is ignored.
        """
        rng = _coerce_rng(rng)
        difficulty = _previous_difficulty(previous_view)
        best_times = _previous_best_times(previous_view)
        previous_grid = _previous_grid(previous_view)
        state = self._fresh_state(difficulty, best_times, rng)
        if previous_grid is not None and _same_board(state["grid"], previous_grid):
            for _ in range(RESTART_ATTEMPTS):
                candidate = self._fresh_state(difficulty, best_times, rng)
                if not _same_board(candidate["grid"], previous_grid):
                    state = candidate
                    break
            else:
                self._vary_board(state["grid"], previous_grid)
        return state

    def _fresh_state(self, difficulty, best_times, rng):
        spec = DIFFICULTIES[resolve_difficulty(difficulty)]
        rows, cols = spec["rows"], spec["cols"]
        grid = _deal(difficulty, rng)
        total_pairs = rows * cols // 2
        return {
            "rows": rows,
            "cols": cols,
            "difficulty": resolve_difficulty(difficulty),
            "grid": grid,
            "remaining": rows * cols,
            "pairs_left": total_pairs,
            "matched_pairs": 0,
            "moves": 0,
            "status": "playing",
            "started_at": None,
            "ended_at": None,
            "paused_at": None,
            "selected": None,
            "hint": None,
            "hint_count": 0,
            "best_times": _normalize_best_times(best_times),
            "new_best": False,
            "shuffle_count": 0,
            "auto_shuffle_count": 0,
            "event_seq": 0,
            "last_event": {"seq": 0, "type": "start"},
        }

    @staticmethod
    def _vary_board(grid, previous_grid):
        """Deterministic last resort: swap two different tiles so the board differs."""
        rows, cols = len(grid), len(grid[0])
        for r1 in range(rows):
            for c1 in range(cols):
                for r2 in range(r1, rows):
                    for c2 in range(cols):
                        if (r2, c2) <= (r1, c1) or grid[r1][c1] == grid[r2][c2]:
                            continue
                        grid[r1][c1], grid[r2][c2] = grid[r2][c2], grid[r1][c1]
                        if not _same_board(grid, previous_grid) and has_connectable_pair(grid):
                            return True
                        grid[r1][c1], grid[r2][c2] = grid[r2][c2], grid[r1][c1]
        return False

    # -------------------------------------------------------- room lifecycle
    def on_pause(self, data, now):
        """Freeze a started round's clock at *now* while the room is paused.

        Only a non-terminal round whose first pick has started the timer is
        marked; a not-yet-started round, a finished/stopped round, an already
        paused round and an invalid ``now`` are left untouched.  The first
        pause timestamp wins so repeated notifications are idempotent.
        """
        if not isinstance(data, dict):
            return
        if data.get("status") in ("won", "stopped"):
            return
        started_at = _timestamp_float(data.get("started_at"))
        if started_at is None:
            return
        existing = _timestamp_float(data.get("paused_at"))
        if existing is not None and existing >= started_at:
            return
        now_value = _timestamp_float(now)
        if now_value is None or now_value < started_at:
            return
        data["paused_at"] = now_value

    def on_resume(self, data, now):
        """Resume a paused round, excluding the pause from ``elapsed``.

        The pause duration (``now - paused_at``, never negative, capped at
        ``ended_at`` for a round that ended while paused) is added to
        ``started_at`` before ``paused_at`` is cleared.  Repeated resumes,
        legacy data without ``paused_at`` and invalid timestamps are safe
        no-ops; a malformed marker is simply cleared.
        """
        if not isinstance(data, dict):
            return
        paused_at = data.get("paused_at")
        if paused_at is None:
            return
        paused_value = _timestamp_float(paused_at)
        if paused_value is None:
            # "garbage" and integers too large for a float are both malformed.
            data["paused_at"] = None
            return
        now_value = _timestamp_float(now)
        if now_value is None:
            return
        started_at = _timestamp_float(data.get("started_at"))
        if started_at is not None and paused_value < started_at:
            data["paused_at"] = None
            return
        ended_at = _timestamp_float(data.get("ended_at"))
        if started_at is not None:
            limit = ended_at if ended_at is not None else now_value
            duration = max(0.0, min(now_value, limit) - paused_value)
            if duration:
                data["started_at"] = started_at + duration
        data["paused_at"] = None

    def controls(self, data):
        return {"type": "custom", "again_label": "再开一局", "concede_label": "结束本局"}

    # ---------------------------------------------------------------- public
    def public(self, data, viewer="human"):
        """Explicit allowlist of public state; always fresh copies.

        No RNG, solver information, hint counters, event sequence counters or
        other private bookkeeping leaves this method.  Tolerant of malformed
        or partial saves: unknown grid cells become empty and counts are
        derived from the sanitized grid.
        """
        source = data if isinstance(data, dict) else {}
        difficulty = resolve_difficulty(source.get("difficulty"))
        spec = DIFFICULTIES[difficulty]
        rows, cols = spec["rows"], spec["cols"]
        grid = _public_grid(source.get("grid"), rows, cols)
        remaining = _count_tiles(grid)
        total_pairs = rows * cols // 2
        pairs_left = remaining // 2
        matched_pairs = total_pairs - pairs_left
        raw_status = source.get("status")
        status = raw_status if type(raw_status) is str and raw_status in STATUSES else "playing"
        best_times = _normalize_best_times(source.get("best_times"))
        started_at = source.get("started_at")
        started_at = _timestamp_float(started_at)
        outcome = "puzzle_win" if status == "won" else "stopped" if status == "stopped" else ""
        moves_value = source.get("moves")
        moves_value = moves_value if _is_plain_int(moves_value) and moves_value >= 0 else 0
        shuffle_count = source.get("shuffle_count")
        shuffle_count = shuffle_count if _is_plain_int(shuffle_count) and shuffle_count >= 0 else 0
        auto_shuffle_count = source.get("auto_shuffle_count")
        auto_shuffle_count = (auto_shuffle_count
                              if _is_plain_int(auto_shuffle_count) and auto_shuffle_count >= 0 else 0)
        difficulties = [
            {
                "id": key,
                "name": DIFFICULTIES[key]["name"],
                "rows": DIFFICULTIES[key]["rows"],
                "cols": DIFFICULTIES[key]["cols"],
                "total_pairs": DIFFICULTIES[key]["rows"] * DIFFICULTIES[key]["cols"] // 2,
                "best_time": best_times[key],
            }
            for key in DIFFICULTY_ORDER
        ]
        return {
            "rows": rows,
            "cols": cols,
            "difficulty": difficulty,
            "difficulty_name": spec["name"],
            "difficulties": difficulties,
            "grid": [list(row) for row in grid],
            "remaining": remaining,
            "total_pairs": total_pairs,
            "pairs_left": pairs_left,
            "matched_pairs": matched_pairs,
            "moves": moves_value,
            "elapsed": self._elapsed(source),
            "started": started_at is not None,
            "started_at": started_at,
            "selected": _selected_view(source.get("selected"), rows, cols),
            "hint": _hint_view(source.get("hint"), rows, cols),
            "last_event": _event_view(source.get("last_event"), rows, cols),
            "status": status,
            "finished": status != "playing",
            "outcome": outcome,
            "best_time": best_times[difficulty],
            "best_times": dict(best_times),
            "new_best": status == "won" and source.get("new_best") is True,
            "shuffle_count": shuffle_count,
            "auto_shuffle_count": auto_shuffle_count,
        }

    # ----------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        if not self._data_ok(data):
            return Turn("这局连连看的状态还不完整，点“再开一局”重新发牌吧。", generated=True)
        level = parse_level(text)
        if level is not None:
            return self._select_level(data, level, rng)
        command = parse_move(text, data["rows"], data["cols"])
        if command is None:
            return Turn(
                "没认出这一步操作。在棋盘上点两张相同的牌就能连；重排请点“重排”，提示在“更多”里。"
                "格式不对、位置越界或点了空格都不会改动棋盘。",
                generated=True,
            )
        status = data["status"]
        if status == "won":
            return Turn("这一局的图案已经全部消完啦，想再玩可以点“再开一局”。", "impressed", generated=True)
        if status == "stopped":
            return Turn("这一局已经收起来了，点“再开一局”重新发牌吧。", generated=True)
        action = command["action"]
        if action == "shuffle":
            return self._manual_shuffle(data, rng)
        if action == "hint":
            return self.hint(data)
        return self._pick(data, command["row"], command["col"], rng)

    def _select_level(self, data, target, rng):
        """Switch difficulty before the first pick; never starts the clock."""
        current = resolve_difficulty(data.get("difficulty"))
        locked = (
            data.get("status") != "playing"
            or data.get("started_at") is not None
            or data.get("moves", 0) > 0
            or data.get("selected") is not None
        )
        if locked:
            if data.get("status") != "playing":
                return Turn(
                    f"这一局已经结束，「{difficulty_name(current)}」难度已锁定，不能再切换；"
                    "点“再开一局”会沿用当前难度，新一局的第一张牌落下前可以再换。这一步没有改动棋盘。",
                    generated=True,
                )
            return Turn(
                f"棋盘已经开始了，「{difficulty_name(current)}」难度已锁定；"
                "点“再开一局”会沿用当前难度，新一局开始前可以再换。这一步没有改动棋盘。",
                generated=True,
            )
        if target == current:
            spec = DIFFICULTIES[current]
            return Turn(
                f"当前已经是「{spec['name']}」难度：{spec['rows']}×{spec['cols']}，共 "
                f"{spec['rows'] * spec['cols'] // 2} 对图案。棋盘没有变化。",
                generated=True,
            )
        best_times = _normalize_best_times(data.get("best_times"))
        fresh = self._fresh_state(target, best_times, _coerce_rng(rng))
        fresh["last_event"] = {"seq": 0, "type": "level", "difficulty": target}
        data.clear()
        data.update(fresh)
        spec = DIFFICULTIES[target]
        return Turn(
            f"已切换到「{spec['name']}」难度：{spec['rows']}×{spec['cols']}，共 "
            f"{spec['rows'] * spec['cols'] // 2} 对图案（{spec['symbols']} 种符号，每种 {spec['copies']} 张）。"
            "还没有开始计时；第一张牌落下后难度锁定，点一张牌开始吧。",
            "playful", generated=True,
        )

    def _pick(self, data, row, col, rng):
        grid = data["grid"]
        symbol = grid[row][col]
        if not _filled(symbol):
            return Turn(f"{position(row, col)}已经空了，换一张还有图案的牌吧。这一步没有改动棋盘。",
                        generated=True)
        # A missing or unusable (e.g. huge-int / nan) timestamp means the round
        # has not really started; the first legal pick repairs it.  A valid
        # int/float timestamp is kept untouched.
        started = _timestamp_float(data.get("started_at")) is None
        if started:
            now_value = _timestamp_float(self._clock())
            data["started_at"] = now_value if now_value is not None else float(_now())
        data["hint"] = None
        selected = data.get("selected")
        if selected is None:
            data["selected"] = {"row": row, "col": col}
            seq = self._next_seq(data)
            data["last_event"] = {"seq": seq, "type": "select",
                                  "coordinates": [[row, col]], "symbol": symbol}
            lead = "计时开始，" if started else ""
            return Turn(
                f"{lead}选中了{position(row, col)}的「{symbol}」。再点一张相同的牌，看看能不能用不超过两个转角连起来。",
                "curious", generated=True,
            )
        first_row, first_col = selected["row"], selected["col"]
        if (first_row, first_col) == (row, col):
            data["selected"] = None
            seq = self._next_seq(data)
            data["last_event"] = {"seq": seq, "type": "deselect",
                                  "coordinates": [[row, col]], "symbol": symbol}
            return Turn(f"取消了{position(row, col)}的选择。", generated=True)

        first_symbol = grid[first_row][first_col]
        data["moves"] = int(data.get("moves", 0)) + 1
        seq = self._next_seq(data)
        coordinates = [[first_row, first_col], [row, col]]
        if first_symbol != symbol:
            data["selected"] = {"row": row, "col": col}
            data["last_event"] = {"seq": seq, "type": "mismatch", "reason": "different",
                                  "coordinates": coordinates, "symbols": [first_symbol, symbol]}
            return Turn(
                f"图案不同：{position(first_row, first_col)}是「{first_symbol}」，"
                f"{position(row, col)}是「{symbol}」。没有消去，已改选{position(row, col)}。",
                "playful", generated=True,
            )

        points = path((first_row, first_col), (row, col), grid)
        if points is None:
            data["selected"] = {"row": row, "col": col}
            data["last_event"] = {"seq": seq, "type": "mismatch", "reason": "blocked",
                                  "coordinates": coordinates, "symbols": [first_symbol, symbol]}
            return Turn(
                f"都是「{symbol}」，但{position(first_row, first_col)}和{position(row, col)}之间"
                "找不到不超过两个转角的空路（可以绕棋盘外圈）。没有消去，已改选"
                f"{position(row, col)}。",
                "playful", generated=True,
            )

        turns = turn_count(points)
        flat_path = [[r, c] for r, c in points]
        grid[first_row][first_col] = 0
        grid[row][col] = 0
        data["selected"] = None
        data["hint"] = None
        data["remaining"] = max(0, int(data.get("remaining", 0)) - 2)
        data["pairs_left"] = max(0, int(data.get("pairs_left", 0)) - 1)
        data["matched_pairs"] = int(data.get("matched_pairs", 0)) + 1
        if data["remaining"] <= 0:
            return self._win(data, row, col, coordinates, symbol, flat_path, turns, seq)

        data["last_event"] = {"seq": seq, "type": "remove", "coordinates": coordinates,
                              "symbol": symbol, "path": flat_path, "turns": turns}
        lead = f"消去{position(first_row, first_col)}和{position(row, col)}的「{symbol}」（{turns} 个转角）！"
        if has_connectable_pair(grid):
            return Turn(f"{lead}还剩 {data['pairs_left']} 对图案，继续找下一对吧。",
                        "playful", generated=True)

        # Deadlock: no connectable pair remains although tiles are left.  A
        # shuffle that guarantees at least one pair keeps the round playable.
        data["auto_shuffle_count"] = int(data.get("auto_shuffle_count", 0)) + 1
        moved = _shuffle_until_playable(grid, _coerce_rng(rng))
        data["last_event"] = {"seq": seq, "type": "auto_shuffle", "coordinates": coordinates,
                              "symbol": symbol, "path": flat_path, "turns": turns,
                              "auto_shuffle_count": data["auto_shuffle_count"], "moved": moved}
        return Turn(
            f"{lead}剩下的牌暂时没有能连上的对子，已自动重排 {moved} 张牌"
            f"（第 {data['auto_shuffle_count']} 次自动重排），并保证至少有一对能连上。"
            f"还剩 {data['pairs_left']} 对，继续找下一对吧。",
            "curious", generated=True,
        )

    def _win(self, data, row, col, coordinates, symbol, flat_path, turns, seq):
        data["status"] = "won"
        now_value = _timestamp_float(self._clock())
        data["ended_at"] = now_value if now_value is not None else float(_now())
        data["selected"] = None
        data["hint"] = None
        elapsed = self._elapsed(data)
        difficulty = resolve_difficulty(data.get("difficulty"))
        best_times = _normalize_best_times(data.get("best_times"))
        previous = best_times[difficulty]
        # A record is a whole number of seconds inside [MIN_BEST_TIME,
        # MAX_BEST_TIME].  Clamping the upper bound keeps ``best_times`` a
        # valid, persistable record even when a clock anomaly makes a round
        # last longer than a day (previously 86401+ poisoned ``_data_ok``).
        record = max(MIN_BEST_TIME, min(elapsed, MAX_BEST_TIME))
        new_best = previous is None or record < previous
        if new_best:
            best_times[difficulty] = record
        data["best_times"] = best_times
        data["new_best"] = new_best
        data["last_event"] = {"seq": seq, "type": "win", "coordinates": coordinates,
                              "symbol": symbol, "path": flat_path, "turns": turns,
                              "new_best": new_best}
        total_pairs = data["rows"] * data["cols"] // 2
        moves = int(data.get("moves", 0))
        best = best_times[difficulty]
        if new_best:
            record_line = f"刷新「{difficulty_name(difficulty)}」最佳用时：{best} 秒！"
        else:
            record_line = (f"「{difficulty_name(difficulty)}」最佳用时仍是 {best} 秒，"
                           "本局没有刷新纪录，再快一点就能超过它。")
        return Turn(
            f"消去{position(coordinates[0][0], coordinates[0][1])}和"
            f"{position(coordinates[1][0], coordinates[1][1])}的「{symbol}」（{turns} 个转角）！"
            f"全部 {total_pairs} 对图案都消完啦，用时 {elapsed} 秒、共 {moves} 步。"
            f"{record_line}这局连连看完成，点“再开一局”可以重新发牌。",
            "impressed", True, "puzzle_win", generated=True,
        )

    def _manual_shuffle(self, data, rng):
        grid = data["grid"]
        if data.get("remaining", 0) <= 0:
            return Turn("棋盘已经空了，没有可以重排的牌。", generated=True)
        moved = _shuffle_until_playable(grid, _coerce_rng(rng))
        data["shuffle_count"] = int(data.get("shuffle_count", 0)) + 1
        data["selected"] = None
        data["hint"] = None
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "shuffle",
                              "shuffle_count": data["shuffle_count"], "moved": moved}
        return Turn(
            f"已把剩下的 {data['remaining']} 张牌重新打乱（第 {data['shuffle_count']} 次手动重排），"
            f"挪动了 {moved} 张牌，并保证至少有一对能连上。重排不计步、不影响计时，继续找下一对吧。",
            "playful", generated=True,
        )

    # ------------------------------------------------------------------ hint
    def hint(self, data):
        """Highlight one currently connectable pair without touching the board."""
        status = data.get("status") if isinstance(data, dict) else None
        if status == "won":
            return Turn("全部图案都已经消完啦，不需要提示了。想再玩点“再开一局”。",
                        "impressed", generated=True)
        if status == "stopped":
            return Turn("这一局已经收起来了，点“再开一局”重新开始后再要提示吧。这一步没有改动棋盘。",
                        generated=True)
        if not self._data_ok(data):
            return Turn("这局的状态还不完整，点“再开一局”重新发牌吧。", generated=True)
        pairs = find_pairs(data["grid"])
        if not pairs:
            return Turn(
                "现在没有直接能连上的对子，可以点棋盘下的“重排”打乱剩余图案，再找找看。"
                "这一步没有改动棋盘。",
                "curious", generated=True,
            )
        count = data.get("hint_count")
        count = count if _is_plain_int(count) and count >= 0 else 0
        chosen = pairs[count % len(pairs)]
        (first_row, first_col), (second_row, second_col) = chosen["coordinates"]
        symbol = chosen["symbol"]
        text = (f"{position(first_row, first_col)}和{position(second_row, second_col)}"
                f"都是「{symbol}」，现在就能连起来（{chosen['turns']} 个转角）。")
        data["hint"] = {"coordinates": [[first_row, first_col], [second_row, second_col]],
                        "symbol": symbol, "text": text}
        data["hint_count"] = count + 1
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "hint", "symbol": symbol,
                              "coordinates": [[first_row, first_col], [second_row, second_col]]}
        return Turn(
            f"给你一点提示：{text}这一步不计步、不会开始计时，棋盘也没有变化；"
            "两张牌会高亮到你下一次操作。",
            "playful", generated=True,
        )

    # --------------------------------------------------------------- endings
    def concede(self, data):
        if not isinstance(data, dict):
            return Turn("这一局先收在这里，下次再一起玩。", "relaxed", True, "stopped", generated=True)
        status = data.get("status")
        if status == "stopped":
            return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)
        if status == "won":
            return Turn("这一局已经全部消完啦，想再玩可以点“再开一局”。",
                        "relaxed", True, "puzzle_win", generated=True)
        data["selected"] = None
        data["hint"] = None
        data["status"] = "stopped"
        if _timestamp_float(data.get("started_at")) is not None:
            now_value = _timestamp_float(self._clock())
            data["ended_at"] = now_value if now_value is not None else float(_now())
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "stopped"}
        return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)

    def _stopped_facts(self, data):
        difficulty = resolve_difficulty(data.get("difficulty") if isinstance(data, dict) else None)
        spec = DIFFICULTIES[difficulty]
        raw_grid = data.get("grid") if isinstance(data, dict) else None
        grid = _public_grid(raw_grid, spec["rows"], spec["cols"])
        remaining = _count_tiles(grid)
        pairs_left = remaining // 2
        moves = _view_int(data if isinstance(data, dict) else {}, "moves", 0)
        if _timestamp_float(data.get("started_at") if isinstance(data, dict) else None) is None:
            return (f"这一局连连看先收在这里：还没有落子，棋盘上还有 {remaining} 张牌（{pairs_left} 对）。"
                    "想继续时点“再开一局”，下一局会重新发牌。")
        elapsed = self._elapsed(data)
        return (f"这一局连连看先收在这里：还剩 {remaining} 张牌（{pairs_left} 对）未消，"
                f"已走 {moves} 步、用时 {elapsed} 秒。"
                "想继续时点“再开一局”，下一局会重新发牌。")

    # ------------------------------------------------------------ text / copy
    def opening(self, data):
        difficulty = resolve_difficulty(data.get("difficulty") if isinstance(data, dict) else None)
        spec = DIFFICULTIES[difficulty]
        total_pairs = spec["rows"] * spec["cols"] // 2
        best = _normalize_best_times(data.get("best_times") if isinstance(data, dict) else None)[difficulty]
        record = (f"你在这个难度下的最佳用时是 {best} 秒，看看能不能刷新它。"
                  if best else "还没有最佳用时记录，第一次通关就会留下成绩。")
        return Turn(
            f"连连看开始啦：{spec['rows']}×{spec['cols']} 的棋盘上铺着 {total_pairs} 对图案"
            f"（{spec['symbols']} 种符号，每种 {spec['copies']} 张），当前是「{spec['name']}」难度。"
            "规则很简单：点两张相同的牌，只要它们之间能用不超过两个转角的空路连起来"
            "（可以绕棋盘外圈一圈）就能一起消掉；图案不同或路被挡住时，会改选你新点的那张。"
            "新一局的第一张牌落下前，可以在棋盘上方切换「轻松 6×6」和「经典 8×8」，"
            "第一张牌落下后难度锁定。第一次点击才开始计时；全部消完就过关。"
            "如果消完后剩下的牌没有能连的对子，会自动重排；也可以点棋盘下的“重排”手动打乱，"
            "提示在“更多”里。"
            f"{record}先点一张牌开始吧。",
            "playful", generated=True,
        )

    def instructions(self, data):
        difficulty = resolve_difficulty(data.get("difficulty") if isinstance(data, dict) else None)
        spec = DIFFICULTIES[difficulty]
        rows, cols = spec["rows"], spec["cols"]
        total_pairs = rows * cols // 2
        return (
            "连连看是单人益智消除游戏，两档难度：轻松为 6×6（36 张牌、18 对，9 种符号每种 4 张），"
            "经典为 8×8（64 张牌、32 对，16 种符号每种 4 张，默认）。棋盘由服务端用随机数发牌，"
            "全部格子都有图案，每种符号出现偶数次，所以整盘一定可以消完。"
            f"当前难度为「{spec['name']}」，{rows}×{cols}、{total_pairs} 对。"
            "玩法：点击一张牌选中它（金色高亮）；再点一张不同的牌就尝试配对。若两张图案不同，或图案相同但"
            "找不到合法路径，则不会消去，并改选你新点的那张；再次点击已选中的牌可取消选择。"
            "若两张图案相同且存在合法路径，它们会一起消去，服务端在 last_event.path 中返回连接线经过的"
            "折点坐标（0-based 行列，含两端点，转角数 turns 为 0/1/2），前端据此画连线动画。"
            "路径规则：从 A 到 B 的折线只能经过空格，最多转两次弯（不超过两个转角）；允许绕出棋盘边界，在棋盘外一圈的"
            "空位（行 -1 或 rows、列 -1 或 cols）绕行；A、B 是端点，可以占据牌。"
            "步数：每尝试配对一次（点下第二张不同的牌）moves 加 1，无论是否消去；选中、取消、提示和重排不计步。"
            "已消对数记作 matched_pairs，剩余对数为 pairs_left，剩余牌数为 remaining。"
            "死局保护：每次消去后，如果还有牌但已经不存在可连的对子，服务端会自动把剩余图案重新排列到"
            "原来有牌的位置上（符号计数不变），最多尝试 60 次随机洗牌，仍不行就用确定性的兜底布局"
            "（把一对相同符号放到两个“各自所在列最靠上”的牌位上，它们一定能经棋盘上边界相连），"
            "所以不会卡死；auto_shuffle_count 记录自动重排次数，last_event.type 为 auto_shuffle，"
            "并且仍然带着这次消去的 path 和 coordinates 供前端播放动画。"
            "也可以点棋盘下的“重排”按钮提交 {\"action\":\"shuffle\"} 手动打乱剩余图案：符号计数不变、"
            "不计步、不影响计时、同样保证至少有一对能连，shuffle_count 加 1。"
            "提示：公共“更多 → 提示”调用 Game.hint(data)，也会选中当前一对真正可连的相同牌，"
            "写入 hint（coordinates 与说明文字）并高亮两张牌；不改棋盘、不消对、不计步、不开始计时，"
            "下一次合法操作会清除提示。没有可连对子时只返回说明，不会擅自改盘。"
            "计时：第一次合法点击（点到有图案的格子）写入 started_at 并开始计时；elapsed 为整数秒。"
            "暂停时 on_pause 记录 paused_at 冻结用时，继续时 on_resume 把暂停时长顺延到 started_at 并清除"
            "paused_at；重复、乱序或非法的暂停/恢复时间都是安全无操作。主动结束、中途重开不记成绩。"
            "最佳用时：每个难度各自记录 best_times（整数秒，1–86400；无成绩为 None），只有消完全部图案"
            "过关（outcome 为 puzzle_win）才可能刷新纪录：本局记入成绩的用时为 "
            "max(1, min(elapsed, 86400))（超过 24 小时或时钟异常时按 86400 秒记，但本局实际 elapsed 照常显示），"
            "严格小于旧纪录或首次才更新并标记 new_best；best_time 为当前难度的最佳成绩。"
            "损坏存档容错：时间戳为 10**400 这类超大整数时不会崩溃——无法换算的暂停/结束标记会被忽略，"
            "public 中不可表示的 started_at 归一为 None、elapsed 记 0；首次合法点击会把不可用的 "
            "started_at 修复为服务端当前时间。"
            "重开/再来一局（restart）只从 previous_view 读取合法的 difficulty 和 best_times；"
            "grid 仅用于比较、避免连续两局发到完全相同的初始盘，不会复制为规则状态；"
            "其它字段（棋盘、计数、status、outcome、selected、hint 等）一律不信任，全部重新计算。"
            "网页通过 api.move 提交 JSON：{\"action\":\"pick\",\"row\":0,\"col\":0} 或直接 "
            "{\"row\":0,\"col\":0}（row/col 为 0-based 整数）；{\"action\":\"shuffle\"} 手动重排；"
            "{\"action\":\"hint\"} 等价于提示；{\"action\":\"level\",\"value\":\"easy\"} 或 "
            "{\"action\":\"level\",\"value\":\"classic\"} 只能在第一张牌落下前切换难度，开始后锁定。"
            "所有输入走严格白名单：坏 JSON、真值/浮点/字符串数字、越界、空格、未知 action、额外字段都不会"
            "改动状态、不会消耗随机数、不会崩溃；终局（won）或已结束（stopped）后的一切操作都只返回说明。"
            "主动结束（concede）令 status=stopped、outcome=stopped；全部消完令 status=won、outcome=puzzle_win。"
            "公开字段：rows、cols、difficulty、difficulty_name、difficulties、grid（0 或符号字符串）、"
            "remaining、total_pairs、pairs_left、matched_pairs、moves、elapsed、started、started_at、"
            "selected、hint、last_event、status、finished、outcome、best_time、best_times、new_best、"
            "shuffle_count、auto_shuffle_count。public 每次返回全新副本，不泄露随机数状态或内部计数。"
        )

    def describe_action(self, data, text):
        level = parse_level(text)
        if level is not None:
            if self._level_locked(data):
                return "尝试在难度锁定后切换难度（没有生效）"
            spec = DIFFICULTIES[level]
            return f"切换到「{spec['name']}」难度（{spec['rows']}×{spec['cols']}）"
        source = data if isinstance(data, dict) else {}
        difficulty = resolve_difficulty(source.get("difficulty"))
        spec = DIFFICULTIES[difficulty]
        command = parse_move(text, spec["rows"], spec["cols"])
        if command is None:
            return "尝试执行无效的连连看操作（已忽略）"
        action = command["action"]
        if action == "shuffle":
            return "重排剩余图案"
        if action == "hint":
            return "查看提示"
        row, col = command["row"], command["col"]
        grid = _public_grid(source.get("grid"), spec["rows"], spec["cols"])
        symbol = grid[row][col]
        if symbol == 0:
            return f"点了已经是空位的{position(row, col)}"
        return f"点选{position(row, col)}的「{symbol}」"

    def scene_details(self, view):
        if not isinstance(view, dict):
            return None
        difficulty = resolve_difficulty(view.get("difficulty"))
        spec = DIFFICULTIES[difficulty]
        rows, cols = spec["rows"], spec["cols"]
        total_pairs = rows * cols // 2
        raw_grid = view.get("grid")
        shape = _grid_shape(raw_grid)
        if shape is not None and shape[0] == rows and shape[1] == cols:
            grid = _public_grid(raw_grid, rows, cols)
            remaining = _count_tiles(grid)
        else:
            grid = None
            remaining = max(0, min(rows * cols, _view_int(view, "remaining", 0)))
        pairs_left = remaining // 2
        matched_pairs = total_pairs - pairs_left
        moves = max(0, _view_int(view, "moves", 0))
        elapsed = max(0, _view_int(view, "elapsed", 0))
        status = view.get("status") if view.get("status") in STATUSES else "unknown"
        outcome = view.get("outcome") if isinstance(view.get("outcome"), str) else ""
        best_times = _normalize_best_times(view.get("best_times"))
        best_time = _normalize_best_times({difficulty: view.get("best_time")})[difficulty]
        if best_time is None:
            best_time = best_times[difficulty]
        new_best = status == "won" and view.get("new_best") is True and best_time is not None
        shuffle_count = max(0, _view_int(view, "shuffle_count", 0))
        auto_shuffle_count = max(0, _view_int(view, "auto_shuffle_count", 0))
        event = _event_view(view.get("last_event"), rows, cols) if isinstance(view.get("last_event"), dict) else {}
        last_action = self._event_summary(event)
        hint = _hint_view(view.get("hint"), rows, cols)
        hint_text = ""
        if hint:
            (first_row, first_col), (second_row, second_col) = hint["coordinates"]
            hint_text = (f"{position(first_row, first_col)}和{position(second_row, second_col)}"
                         f"都是「{hint['symbol']}」")

        head = f"连连看（{rows}×{cols}，「{spec['name']}」难度）"
        if status == "won":
            summary = (f"{head}：全部 {total_pairs} 对图案都消完啦，用时 {elapsed} 秒、共 {moves} 步。")
            if new_best:
                summary += f"刷新「{spec['name']}」最佳用时：{best_time} 秒。"
            elif best_time is not None:
                summary += f"「{spec['name']}」最佳用时 {best_time} 秒未刷新。"
        elif status == "stopped":
            summary = (f"{head}：已主动结束本局，还剩 {pairs_left}/{total_pairs} 对（{remaining} 张牌）未消，"
                       f"已走 {moves} 步、用时 {elapsed} 秒。")
        elif status == "playing":
            summary = (f"{head}：还剩 {pairs_left}/{total_pairs} 对（{remaining} 张牌）未消，"
                       f"已走 {moves} 步、用时 {elapsed} 秒。")
            if best_time is not None:
                summary += f"当前难度最佳用时 {best_time} 秒。"
            if auto_shuffle_count:
                summary += f"已自动重排 {auto_shuffle_count} 次。"
            if last_action:
                summary += f"最近动作：{last_action}。"
            if hint_text:
                summary += f"提示：{hint_text}现在能连起来。"
        else:
            summary = (f"{head}：还剩 {pairs_left}/{total_pairs} 对（{remaining} 张牌）未消，"
                       f"已走 {moves} 步、用时 {elapsed} 秒。")
        return {
            "summary": summary,
            "progress": f"{matched_pairs}/{total_pairs}",
            "remaining": remaining,
            "pairs_left": pairs_left,
            "matched_pairs": matched_pairs,
            "total_pairs": total_pairs,
            "moves": moves,
            "elapsed": elapsed,
            "difficulty": difficulty,
            "difficulty_name": spec["name"],
            "best_time": best_time,
            "new_best": new_best,
            "shuffle_count": shuffle_count,
            "auto_shuffle_count": auto_shuffle_count,
            "status": status,
            "outcome": outcome,
            "last_action": last_action,
            "hint": hint_text,
        }

    def _event_summary(self, event):
        kind = event.get("type") if isinstance(event, dict) else ""
        coordinates = event.get("coordinates") if isinstance(event, dict) else None
        if not isinstance(coordinates, list):
            coordinates = []
        points = [position(item[0], item[1]) for item in coordinates
                  if isinstance(item, list) and len(item) == 2
                  and _is_plain_int(item[0]) and _is_plain_int(item[1])]
        symbol = event.get("symbol", "") if isinstance(event, dict) else ""
        pair = "和".join(points[:2])
        if kind == "start":
            return "刚刚发好牌，还没有落子"
        if kind == "level":
            return f"切换到「{difficulty_name(event.get('difficulty'))}」难度"
        if kind == "select" and points:
            return f"选中了{points[0]}的「{symbol}」"
        if kind == "deselect" and points:
            return f"取消了{points[0]}的选择"
        if kind == "mismatch" and len(points) == 2:
            if event.get("reason") == "blocked":
                return f"点了{pair}，图案相同但路径被挡住，没有消去"
            return f"点了{pair}，图案不同，没有消去"
        if kind == "remove" and len(points) == 2:
            turns = event.get("turns")
            suffix = f"，路径 {turns} 个转角" if isinstance(turns, int) else ""
            return f"消去了{pair}的「{symbol}」{suffix}"
        if kind == "auto_shuffle" and len(points) == 2:
            count = event.get("auto_shuffle_count")
            tail = f"（第 {count} 次）" if isinstance(count, int) else ""
            return f"消去{pair}的「{symbol}」后没有可连的对子，自动重排了剩余图案{tail}"
        if kind == "win" and len(points) == 2:
            return f"消去最后一对{pair}的「{symbol}」，全部过关"
        if kind == "shuffle":
            count = event.get("shuffle_count")
            return f"手动重排了剩余图案（第 {count} 次）" if isinstance(count, int) else "手动重排了剩余图案"
        if kind == "hint" and len(points) == 2:
            return f"提示{pair}是一对「{symbol}」"
        if kind == "stopped":
            return "主动结束了本局"
        return ""

    # ---------------------------------------------------------------- helpers
    def _next_seq(self, data):
        seq = data.get("event_seq")
        seq = seq + 1 if _is_plain_int(seq) and seq >= 0 else 1
        data["event_seq"] = seq
        return seq

    def _level_locked(self, data):
        if not isinstance(data, dict):
            return False
        return (data.get("status") not in (None, "playing")
                or data.get("started_at") is not None
                or _view_int(data, "moves", 0) > 0
                or data.get("selected") is not None)

    def _elapsed(self, data):
        """Whole elapsed seconds; corrupt or overflowing timestamps mean 0.

        A live pause marker freezes the clock; otherwise a finished round stops
        at ``ended_at`` (or at ``started_at`` when the ending time is missing).
        ``_timestamp_float`` keeps huge integer timestamps from ever raising.
        """
        if not isinstance(data, dict):
            return 0
        started_at = _timestamp_float(data.get("started_at"))
        if started_at is None:
            return 0
        paused_at = _timestamp_float(data.get("paused_at"))
        ended_at = _timestamp_float(data.get("ended_at"))
        if paused_at is not None and paused_at >= started_at:
            # A live pause marker is the cutoff: elapsed stays frozen while the
            # room is paused and even if the round ends before a resume arrives.
            cutoff = paused_at
        elif ended_at is not None:
            cutoff = ended_at
        elif data.get("status") in ("won", "stopped"):
            cutoff = started_at
        else:
            cutoff = _timestamp_float(self._clock())
            if cutoff is None:
                return 0
        try:
            return max(0, int(cutoff - started_at))
        except (TypeError, ValueError, OverflowError):
            return 0

    def _data_ok(self, data):
        """Strict structural check guarding every state-changing entry point."""
        if not isinstance(data, dict):
            return False
        difficulty = data.get("difficulty")
        if type(difficulty) is not str or difficulty not in DIFFICULTIES:
            return False
        spec = DIFFICULTIES[difficulty]
        rows, cols = spec["rows"], spec["cols"]
        if data.get("rows") != rows or data.get("cols") != cols:
            return False
        grid = data.get("grid")
        if not isinstance(grid, list) or len(grid) != rows:
            return False
        counts = {}
        remaining = 0
        for row in grid:
            if not isinstance(row, list) or len(row) != cols:
                return False
            for cell in row:
                if type(cell) is str and cell in SYMBOL_SET:
                    counts[cell] = counts.get(cell, 0) + 1
                    remaining += 1
                elif not (type(cell) is int and cell == 0):
                    return False
        if any(count % 2 for count in counts.values()):
            return False
        status = data.get("status")
        if type(status) is not str or status not in STATUSES:
            return False
        total_pairs = rows * cols // 2
        for key in ("remaining", "pairs_left", "matched_pairs", "moves", "event_seq",
                    "shuffle_count", "auto_shuffle_count"):
            if not _is_plain_int(data.get(key)) or data.get(key) < 0:
                return False
        if data["remaining"] != remaining or data["pairs_left"] != remaining // 2:
            return False
        if data["matched_pairs"] != total_pairs - data["pairs_left"]:
            return False
        if status == "playing" and remaining == 0:
            return False
        if status == "won" and remaining != 0:
            return False
        selected = data.get("selected")
        if selected is not None:
            if not isinstance(selected, dict) or set(selected) != {"row", "col"}:
                return False
            sel_row, sel_col = selected.get("row"), selected.get("col")
            if not _is_plain_int(sel_row) or not _is_plain_int(sel_col):
                return False
            if not (0 <= sel_row < rows and 0 <= sel_col < cols):
                return False
            if not (type(grid[sel_row][sel_col]) is str and grid[sel_row][sel_col] in SYMBOL_SET):
                return False
            if status != "playing":
                return False
            # A real selection is always created by a legal pick, which starts
            # the clock; a selected cell without ``started_at`` is inconsistent.
            if not _is_timestamp(data.get("started_at")):
                return False
        best_times = data.get("best_times")
        if not isinstance(best_times, dict) or set(best_times) != set(DIFFICULTY_ORDER):
            return False
        if any(value is not None and not _valid_best_time(value) for value in best_times.values()):
            return False
        return True
