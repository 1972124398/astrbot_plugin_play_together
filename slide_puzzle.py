"""Server-side rules for the N×N sliding number puzzle ("数字华容道").

The browser only ever sees :meth:`SlidePuzzleGame.public`.  Every round is a
square board with the tiles ``1 .. N²-1`` and one blank (``0``) that starts in
the bottom-right corner.  Three levels are offered::

    easy     轻松   3×3    8 tiles   (60 legal slides of shuffle)
    classic  经典   4×4   15 tiles  (160 legal slides of shuffle, the default)
    expert   挑战   5×5   24 tiles  (260 legal slides of shuffle)

A new board is produced by walking a *solved* board through random legal slides
(never immediately reversing the previous slide, and never returning a solved
board), so every dealt position is solvable by construction.  There is no
inversion-parity guesswork anywhere in the move code.

Web moves are small JSON objects with a strict allowlist::

    {"row": 2, "col": 3}            # tap the cell; it must touch the blank
    {"tile": 7}                     # slide tile 7; it must touch the blank
    {"action": "move", "row": 2, "col": 3}   # same, with an explicit action
    {"action": "undo"}              # undo the last slide (bounded history)
    {"action": "reset"}             # reshuffle the current level, back to ready
    {"action": "level", "value": "easy" | "classic" | "expert"}

``type`` / ``op`` may be used instead of ``action``; ``slide`` / ``click`` are
accepted in place of ``move`` and ``shuffle`` in place of ``reset``.  Anything
else -- malformed JSON, booleans, floats, bare strings, out-of-range rows,
tiles that are not next to the blank, tapping the blank itself, unknown
actions, extra fields, switches after the first slide -- is ignored without
touching a single field or consuming any randomness.

Levels may only be changed while the round is still ``ready`` (no successful
slide yet): switching re-deals the target level into a fresh unstarted board,
never adds a move, never starts the clock and keeps every level's records.
The first successful slide locks the level, starts the server clock and sets
``status`` to ``playing``.  A legal slide that puts every tile home wins the
round with outcome ``puzzle_win``.  Players may concede (``stopped``), undo up
to :data:`UNDO_LIMIT` slides and reshuffle the current level.

Each level keeps a best time (whole seconds) and a best move count, stored in
the private ``data["best_times"]`` / ``data["best_moves"]`` maps.  Only a win
can write a record, and only a strictly better value replaces the previous
one.  :meth:`SlidePuzzleGame.restart` ("再来一局") reads nothing but a plain
``difficulty`` id and the validated per-level records from the previous public
view; every other field is ignored on purpose and invalid input falls back to
``classic`` / no records.

The game overrides :meth:`Game.on_pause` / :meth:`Game.on_resume`: while a
started round is paused ``data["paused_at"]`` freezes ``elapsed`` and the
eventual best time, and resuming shifts ``started_at`` forward by the paused
span so time spent in the pause menu never counts.  Legacy states without the
optional pause markers keep working.

:meth:`SlidePuzzleGame.hint` suggests one legal next slide into the blank
without touching the board, the clock, the move counter or the records.  It
prefers a tile that would land home, then one that gets closer to its home
(Manhattan distance), and is always honest when a suggestion cannot promise
progress.  The public view never exposes the undo history, the shuffle log or
any random state.
"""

import json
import math
import time

from .game_api import PUZZLE_GAMES, Game, Turn

DIFFICULTIES = {
    "easy": {"id": "easy", "name": "轻松", "size": 3, "shuffle": 60},
    "classic": {"id": "classic", "name": "经典", "size": 4, "shuffle": 160},
    "expert": {"id": "expert", "name": "挑战", "size": 5, "shuffle": 260},
}
DIFFICULTY_ORDER = ("easy", "classic", "expert")
DIFFICULTY_IDS = DIFFICULTY_ORDER
DEFAULT_DIFFICULTY = "classic"

STATUSES = ("ready", "playing", "won", "stopped")
EVENT_TYPES = ("start", "move", "undo", "reset", "level", "hint", "win", "stopped")

UNDO_LIMIT = 100
MIN_BEST_TIME = 1
MAX_BEST_TIME = 24 * 60 * 60
MIN_BEST_MOVES = 1
MAX_BEST_MOVES = 100_000

MAX_PAYLOAD = 320
ACTION_FIELDS = ("action", "type", "op")
MOVE_ACTIONS = ("move", "slide", "click")
UNDO_ACTIONS = ("undo",)
RESET_ACTIONS = ("reset", "shuffle")
LEVEL_ACTIONS = ("level",)

# How many times a shuffle is retried when a (possibly hostile) rng keeps
# walking the solved board back onto itself.  After that a fixed two-slide
# scramble is applied so a solved board can never be dealt.
SHUFFLE_ATTEMPTS = 8

_INVALID_COMMAND_TEXT = (
    "没认出这一步操作。可以点按空格旁边相邻的数字，或提交 {\"row\":r,\"col\":c}、"
    "{\"tile\":值}、{\"action\":\"undo\"}、{\"action\":\"reset\"} 或 "
    "{\"action\":\"level\",\"value\":\"easy|classic|expert\"}。这一步没有生效。"
)
_BROKEN_STATE_TEXT = "这一局数字华容道的数据不完整，点“再来一局”重新洗牌吧。"


# --------------------------------------------------------------------------- board helpers
def solved_board(size):
    """Return a flat solved board: ``1..N²-1`` in row-major order, then 0."""
    return list(range(1, size * size)) + [0]


def neighbors_of(index, size):
    """Tuple of row-major indices orthogonally adjacent to *index*, in bounds."""
    row, col = divmod(index, size)
    cells = []
    if row > 0:
        cells.append(index - size)
    if row + 1 < size:
        cells.append(index + size)
    if col > 0:
        cells.append(index - 1)
    if col + 1 < size:
        cells.append(index + 1)
    return tuple(cells)


def _is_adjacent(first, second, size):
    if not (0 <= first < size * size and 0 <= second < size * size):
        return False
    first_row, first_col = divmod(first, size)
    second_row, second_col = divmod(second, size)
    return abs(first_row - second_row) + abs(first_col - second_col) == 1


def is_solved(board, size):
    """True when *board* is the flat row-major solved layout."""
    if not isinstance(board, (list, tuple)) or size < 2 or len(board) != size * size:
        return False
    return list(board) == solved_board(size)


def is_solvable(board, size):
    """Whether a flat board can reach the solved layout by legal slides.

    Uses the classic inversion-parity rule: odd widths need an even inversion
    count; even widths need ``inversions + blank row from the bottom`` odd.
    Boards that are not a permutation of ``0..N²-1`` are reported unsolvable.
    """
    if not isinstance(board, (list, tuple)) or size < 2 or len(board) != size * size:
        return False
    if any(type(value) is not int for value in board):
        return False
    tiles = [value for value in board if value != 0]
    if len(tiles) != size * size - 1 or sorted(tiles) != list(range(1, size * size)):
        return False
    inversions = 0
    for left in range(len(tiles)):
        for right in range(left + 1, len(tiles)):
            if tiles[left] > tiles[right]:
                inversions += 1
    if size % 2 == 1:
        return inversions % 2 == 0
    blank_row_from_bottom = size - (board.index(0) // size)
    return (inversions + blank_row_from_bottom) % 2 == 1


def _rng_index(rng, count):
    """Draw an index in ``range(count)`` from *rng*, tolerating broken objects."""
    if count <= 1:
        return 0
    chooser = getattr(rng, "randrange", None)
    if callable(chooser):
        try:
            value = chooser(count)
        except Exception:  # noqa: BLE001 - a hostile rng must not crash a deal
            value = None
        if type(value) is int and 0 <= value < count:
            return value
    return 0


def _shuffle(rng, size, steps):
    """Deal a solvable, non-solved board by legal slides from the solved board.

    Each step swaps the blank with a random orthogonal neighbour, excluding the
    cell the blank just came from so a single slide is never immediately
    undone.  Only legal slides are ever performed, so the result is solvable by
    construction.  If a degenerate rng keeps returning to the solved layout,
    the loop retries and finally falls back to a fixed two-slide scramble.
    """
    total = size * size
    solved = solved_board(size)
    for _ in range(max(1, SHUFFLE_ATTEMPTS)):
        board = list(solved)
        blank = total - 1
        previous_blank = None
        for _ in range(max(0, int(steps))):
            choices = [index for index in neighbors_of(blank, size) if index != previous_blank]
            if not choices:
                choices = list(neighbors_of(blank, size))
            pick = choices[_rng_index(rng, len(choices))]
            board[blank], board[pick] = board[pick], board[blank]
            previous_blank, blank = blank, pick
        if board != solved:
            return board, blank
    # Always-non-solved fallback: two different legal slides from the solved
    # board can never restore it.
    board = list(solved)
    blank = total - 1
    first = neighbors_of(blank, size)[0]
    board[blank], board[first] = board[first], board[blank]
    second = next(index for index in neighbors_of(first, size) if index != blank)
    board[first], board[second] = board[second], board[first]
    return board, second


# --------------------------------------------------------------------------- difficulty helpers
def difficulty_name(difficulty=DEFAULT_DIFFICULTY):
    """Display name of a level, falling back to the default level."""
    spec = DIFFICULTIES.get(difficulty) if isinstance(difficulty, str) else None
    return spec["name"] if spec else DIFFICULTIES[DEFAULT_DIFFICULTY]["name"]


def size_for(difficulty=DEFAULT_DIFFICULTY):
    """Side length of a level, falling back to the default level."""
    spec = DIFFICULTIES.get(difficulty) if isinstance(difficulty, str) else None
    return spec["size"] if spec else DIFFICULTIES[DEFAULT_DIFFICULTY]["size"]


def resolve_difficulty(value):
    """Return a known level id; missing/unknown legacy values mean classic."""
    return value if isinstance(value, str) and value in DIFFICULTIES else DEFAULT_DIFFICULTY


def position(row, col):
    """Human-readable, one-based position of a row/column pair."""
    return f"第 {row + 1} 行第 {col + 1} 列"


def _coord(index, size):
    row, col = divmod(index, size)
    return {"row": row, "col": col}


def _direction_word(from_index, to_index, size):
    """Direction a tile travels from *from_index* to *to_index*."""
    from_row, from_col = divmod(from_index, size)
    to_row, to_col = divmod(to_index, size)
    if to_row < from_row:
        return "上"
    if to_row > from_row:
        return "下"
    if to_col < from_col:
        return "左"
    if to_col > from_col:
        return "右"
    return ""


# --------------------------------------------------------------------------- records
def _valid_best_time(value):
    """A recorded best time is a plain (non-bool) positive integer in range."""
    return type(value) is int and MIN_BEST_TIME <= value <= MAX_BEST_TIME


def _valid_best_moves(value):
    """A recorded best move count is a plain (non-bool) positive integer in range."""
    return type(value) is int and MIN_BEST_MOVES <= value <= MAX_BEST_MOVES


def _normalize_best_times(raw):
    """Copy only valid per-level times into a complete three-key mapping."""
    result = {difficulty: None for difficulty in DIFFICULTY_ORDER}
    if isinstance(raw, dict):
        for difficulty in DIFFICULTY_ORDER:
            value = raw.get(difficulty)
            if _valid_best_time(value):
                result[difficulty] = value
    return result


def _normalize_best_moves(raw):
    """Copy only valid per-level move counts into a complete three-key mapping."""
    result = {difficulty: None for difficulty in DIFFICULTY_ORDER}
    if isinstance(raw, dict):
        for difficulty in DIFFICULTY_ORDER:
            value = raw.get(difficulty)
            if _valid_best_moves(value):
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


def _previous_records(previous_view):
    """Read per-level best time / best moves from a prior public view only.

    The primary source is the ``difficulties`` list that :meth:`public` emits:
    every entry must be a plain dict with a known plain-string ``id``; its
    ``best_time`` and ``best_moves`` are accepted only when they are
    non-bool integers inside the allowed ranges.  For forward/backward
    compatibility the ``best_times`` and ``best_moves_by_difficulty`` maps are
    consulted as a fallback when the list is absent or left a level empty.
    Every other field of the view (board, moves, best_time, names, ...) is
    ignored on purpose.
    """
    best_times = {difficulty: None for difficulty in DIFFICULTY_ORDER}
    best_moves = {difficulty: None for difficulty in DIFFICULTY_ORDER}
    if not isinstance(previous_view, dict):
        return best_times, best_moves

    entries = previous_view.get("difficulties")
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            key = entry.get("id")
            if type(key) is not str or key not in DIFFICULTIES:
                continue
            value = entry.get("best_time")
            if _valid_best_time(value):
                best_times[key] = value
            moves = entry.get("best_moves")
            if _valid_best_moves(moves):
                best_moves[key] = moves

    raw_times = previous_view.get("best_times")
    if isinstance(raw_times, dict):
        for difficulty in DIFFICULTY_ORDER:
            value = raw_times.get(difficulty)
            if _valid_best_time(value) and best_times[difficulty] is None:
                best_times[difficulty] = value
    raw_moves = previous_view.get("best_moves_by_difficulty")
    if isinstance(raw_moves, dict):
        for difficulty in DIFFICULTY_ORDER:
            value = raw_moves.get(difficulty)
            if _valid_best_moves(value) and best_moves[difficulty] is None:
                best_moves[difficulty] = value
    return best_times, best_moves


# --------------------------------------------------------------------------- input parsing
def _decode_payload(text):
    """Decode a JSON object from a string or a dict; anything else is ``None``."""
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


def _action_field(payload):
    """Return the single action field name present in *payload*, or ``None``.

    Zero action fields is fine (the direct ``{"row","col"}`` / ``{"tile"}``
    shapes).  More than one (for example both ``action`` and ``type``) is
    ambiguous and rejected.
    """
    present = [key for key in ACTION_FIELDS if key in payload]
    if len(present) > 1:
        return False
    return present[0] if present else None


def parse_command(text, size=None):
    """Parse one allowlisted command, returning ``(kind, value)`` or ``None``.

    ``kind`` is one of ``"move"`` (value ``(row, col)``), ``"tile"`` (value
    ``tile``), ``"undo"``, ``"reset"`` or ``"level"`` (value a known level id).
    Plain integers only: booleans, floats, numeric strings, containers and
    int subclasses are rejected.  When *size* is given the row/column range
    and the tile range are checked here as well.
    """
    payload = _decode_payload(text)
    if payload is None:
        return None
    keys = set(payload)
    action_key = _action_field(payload)
    if action_key is False:
        return None
    action = payload[action_key] if action_key else None
    if action_key and type(action) is not str:
        return None

    if action_key:
        if action in UNDO_ACTIONS:
            return ("undo", None) if keys == {action_key} else None
        if action in RESET_ACTIONS:
            return ("reset", None) if keys == {action_key} else None
        if action in LEVEL_ACTIONS:
            if keys != {action_key, "value"}:
                return None
            value = payload["value"]
            if type(value) is not str or value not in DIFFICULTIES:
                return None
            return ("level", value)
        if action not in MOVE_ACTIONS:
            return None

    remainder = keys - ({action_key} if action_key else set())
    if remainder == {"row", "col"}:
        row, col = payload["row"], payload["col"]
        if type(row) is not int or type(col) is not int:
            return None
        if row < 0 or col < 0:
            return None
        if size is not None and (row >= size or col >= size):
            return None
        return ("move", (row, col))
    if remainder == {"tile"}:
        tile = payload["tile"]
        if type(tile) is not int or tile < 1:
            return None
        if size is not None and tile >= size * size:
            return None
        return ("tile", tile)
    return None


# --------------------------------------------------------------------------- view sanitising
def _is_timestamp(value):
    """A finite, non-boolean epoch-seconds value."""
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value))


def _coord_view(value):
    """Copy a ``{"row": int, "col": int}`` pair, or ``None`` when malformed."""
    if not isinstance(value, dict):
        return None
    row, col = value.get("row"), value.get("col")
    if type(row) is not int or type(col) is not int or row < 0 or col < 0:
        return None
    return {"row": row, "col": col}


def _event_view(event):
    """Copy only the allowlisted fields of the last action event."""
    if not isinstance(event, dict):
        return {"seq": 0, "type": "start"}
    seq = event.get("seq")
    kind = event.get("type")
    view = {
        "seq": seq if type(seq) is int and seq >= 0 else 0,
        "type": kind if kind in EVENT_TYPES else "start",
    }
    tile = event.get("tile")
    if type(tile) is int and tile > 0:
        view["tile"] = tile
    source = _coord_view(event.get("from"))
    target = _coord_view(event.get("to"))
    if source:
        view["from"] = source
    if target:
        view["to"] = target
    if view["type"] == "level":
        level = event.get("difficulty")
        if type(level) is str and level in DIFFICULTIES:
            view["difficulty"] = level
            view["size"] = DIFFICULTIES[level]["size"]
    for flag in ("new_best", "new_best_time", "new_best_moves"):
        if type(event.get(flag)) is bool:
            view[flag] = event[flag]
    for key in ("moves", "elapsed"):
        value = event.get(key)
        if type(value) is int and value >= 0:
            view[key] = value
    return view


def _hint_view(hint):
    """Copy only the allowlisted fields of the stored hint, or ``None``."""
    if not isinstance(hint, dict):
        return None
    tile = hint.get("tile")
    row, col = hint.get("row"), hint.get("col")
    to_row, to_col = hint.get("to_row"), hint.get("to_col")
    text = hint.get("text")
    if type(tile) is not int or tile < 1:
        return None
    if any(type(value) is not int or value < 0 for value in (row, col, to_row, to_col)):
        return None
    if type(text) is not str or not text or len(text) > 200:
        return None
    kind = hint.get("kind")
    return {
        "tile": tile,
        "row": row,
        "col": col,
        "to_row": to_row,
        "to_col": to_col,
        "kind": kind if isinstance(kind, str) else "",
        "text": text,
    }


def _last_move_view(last_event):
    """The last slide-like event as a ``last_move`` dict, or ``None``."""
    if not isinstance(last_event, dict) or last_event.get("type") not in ("move", "undo", "win"):
        return None
    if "tile" not in last_event or "from" not in last_event or "to" not in last_event:
        return None
    return {
        "type": last_event["type"],
        "tile": last_event["tile"],
        "from": dict(last_event["from"]),
        "to": dict(last_event["to"]),
    }


def _now():
    return time.time()


# --------------------------------------------------------------------------- the game
class SlidePuzzleGame(Game):
    """N×N sliding number puzzle with three levels and per-level best records."""

    name = "数字华容道"
    short_name = "华容道"
    aliases = (
        "数字华容道", "华容道", "滑块拼图", "数字滑块", "滑块", "十五数码", "数字推盘",
        "15 puzzle", "15-puzzle", "fifteen puzzle", "slide puzzle", "slidepuzzle",
        "slide_puzzle", "sliding puzzle",
    )
    description = (
        "三档 N×N 数字滑块拼图：轻松 3×3、经典 4×4、挑战 5×5。每盘都由已解盘面经合法滑动打乱，"
        "盘盘必有解；把 1..N²-1 按行归位、空格留在右下角就过关，还能撤销、重新洗牌，"
        "并刷新每档的最佳用时与最佳步数。"
    )
    icon = "▦"
    category = PUZZLE_GAMES
    duration = "2–8 分钟"
    web_script = "games/slide-puzzle.js"
    player_roles = {
        "human": "用户玩家，负责点按、滑动数字块",
        "ai": "你，AI伙伴，陪玩、观察盘面、支招和聊天",
    }
    quick_messages = (
        ("现在怎么走？", "帮我看看现在这盘数字华容道，下一步可以滑哪个数字、往哪个方向？先别替我下。"),
        ("夸夸这一步", "看看我刚滑的这一步数字华容道，夸夸我的判断吧。"),
        ("我有点卡住", "这盘数字华容道我有点卡住了，陪我理一理接下来先归位哪一块，别直接替我走。"),
        ("歇一会儿", "盯着数字华容道看久了有点累，陪我聊两句放松一下吧。"),
    )

    def __init__(self, clock=None):
        # Tests may inject a deterministic clock; rule state stays JSON-only.
        self._clock = clock if callable(clock) else _now

    # --------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        """Deal a fresh, solvable classic (4×4) board in the ready state."""
        return self._fresh_state(DEFAULT_DIFFICULTY, None, None, rng)

    def restart(self, config, rng, previous_view):
        """Start a fresh round, keeping the previous level and valid records.

        Only a plain, known ``difficulty`` id and the validated per-level
        records are read from *previous_view* (see :func:`_previous_records`).
        Missing, legacy or forged values fall back to ``classic`` / no records.
        """
        difficulty = _previous_difficulty(previous_view)
        best_times, best_moves = _previous_records(previous_view)
        return self._fresh_state(difficulty, best_times, best_moves, rng)

    def _fresh_state(self, difficulty, best_times, best_moves, rng):
        difficulty = resolve_difficulty(difficulty)
        size = DIFFICULTIES[difficulty]["size"]
        board, blank = _shuffle(rng, size, DIFFICULTIES[difficulty]["shuffle"])
        return {
            "difficulty": difficulty,
            "size": size,
            "board": board,
            "blank": blank,
            "moves": 0,
            "history": [],
            "status": "ready",
            "started_at": None,
            "ended_at": None,
            "paused_at": None,
            "best_times": _normalize_best_times(best_times),
            "best_moves": _normalize_best_moves(best_moves),
            "new_best": False,
            "new_best_time": False,
            "new_best_moves": False,
            "hint": None,
            "hint_count": 0,
            "event_seq": 0,
            "last_event": {"seq": 0, "type": "start"},
        }

    # ---------------------------------------------------------- room lifecycle
    def on_pause(self, data, now):
        """Freeze a started round's clock at *now* while the room is paused.

        Only a non-terminal round whose first slide has already started the
        timer is marked; a ready round, a finished/stopped round, an already
        paused round and an invalid ``now`` are left untouched.  The first
        pause timestamp wins so repeated pause notifications are idempotent.
        """
        if not isinstance(data, dict):
            return
        if data.get("status") in ("won", "stopped"):
            return
        started_at = data.get("started_at")
        if not _is_timestamp(started_at):
            return
        existing = data.get("paused_at")
        if _is_timestamp(existing) and float(existing) >= float(started_at):
            return
        if not _is_timestamp(now) or float(now) < float(started_at):
            return
        data["paused_at"] = float(now)

    def on_resume(self, data, now):
        """Resume a paused round, excluding the paused span from ``elapsed``.

        The pause duration (``now - paused_at``, never negative, capped at
        ``ended_at`` for a round that ended while paused) is added to
        ``started_at`` before ``paused_at`` is cleared, so elapsed time keeps
        counting from where it froze.  Repeated resumes, legacy data without
        ``paused_at`` and invalid timestamps are safe no-ops; a malformed
        ``paused_at`` marker is simply cleared.  Terminal rounds only drop the
        marker and never rewrite their recorded start time.
        """
        if not isinstance(data, dict):
            return
        paused_at = data.get("paused_at")
        if paused_at is None:
            return
        if not _is_timestamp(paused_at):
            data["paused_at"] = None
            return
        if not _is_timestamp(now):
            return  # keep the frozen marker until a usable resume time arrives
        started_at = data.get("started_at")
        if _is_timestamp(started_at) and float(paused_at) < float(started_at):
            data["paused_at"] = None  # stale marker from before the round started
            return
        ended_at = data.get("ended_at")
        if _is_timestamp(started_at):
            limit = float(ended_at) if _is_timestamp(ended_at) else float(now)
            duration = max(0.0, min(float(now), limit) - float(paused_at))
            if duration:
                data["started_at"] = float(started_at) + duration
        data["paused_at"] = None

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    # ------------------------------------------------------------------ public
    def public(self, data, viewer="human"):
        """Explicit allowlist of public state; never return the private dict.

        The board is a nested ``N×N`` list of plain integers with ``0`` for the
        blank.  Only hint/event snapshots, never the undo history or shuffle
        internals, are copied out.  Missing or malformed fields fall back to
        safe defaults so an old save can still be rendered.
        """
        source = data if isinstance(data, dict) else {}
        difficulty = self._difficulty(source)
        size = DIFFICULTIES[difficulty]["size"]
        total = size * size - 1
        board = self._view_board(source, size)
        blank = board.index(0)
        rows = [board[row * size:(row + 1) * size] for row in range(size)]
        status = source.get("status") if source.get("status") in STATUSES else "ready"
        best_times = _normalize_best_times(source.get("best_times"))
        best_moves = _normalize_best_moves(source.get("best_moves"))
        moves = source.get("moves")
        moves = moves if type(moves) is int and moves >= 0 else 0
        started_at = source.get("started_at")
        started = _is_timestamp(started_at)
        raw_history = source.get("history")
        undo_available = (status == "playing" and isinstance(raw_history, list)
                          and len(raw_history) > 0)
        status_won = status == "won"
        new_best_time = status_won and source.get("new_best_time") is True
        new_best_moves = status_won and source.get("new_best_moves") is True
        new_best = (new_best_time or new_best_moves
                    or (status_won and source.get("new_best") is True))
        last_event = _event_view(source.get("last_event"))
        hint = _hint_view(source.get("hint"))
        legal = self._legal_moves(board, size)
        difficulties = [
            {
                "id": key,
                "name": DIFFICULTIES[key]["name"],
                "size": DIFFICULTIES[key]["size"],
                "best_time": best_times[key],
                "best_moves": best_moves[key],
            }
            for key in DIFFICULTY_ORDER
        ]
        return {
            "size": size,
            "difficulty": difficulty,
            "difficulty_name": difficulty_name(difficulty),
            "board": rows,
            "blank": _coord(blank, size),
            "legal": legal,
            "moves": moves,
            "elapsed": self._elapsed(source),
            "started": started,
            "started_at": float(started_at) if started else None,
            "status": status,
            "finished": status in ("won", "stopped"),
            "outcome": self._outcome(status),
            "undo_available": undo_available,
            "hint": hint,
            "last_move": _last_move_view(last_event),
            "best_time": best_times[difficulty],
            "best_moves": best_moves[difficulty],
            "best_times": best_times,
            "best_moves_by_difficulty": best_moves,
            "difficulties": difficulties,
            "correct": self._count_correct(board, size),
            "total": total,
            "new_best": new_best,
            "new_best_time": new_best_time,
            "new_best_moves": new_best_moves,
            "last_event": last_event,
        }

    # ------------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        """Apply one allowlisted human command to *data* and return a Turn.

        Never raises on hostile input.  Invalid, locked and terminal requests
        return an explanatory Turn without mutating any field or consuming
        randomness.
        """
        if not self._data_ok(data):
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        size = DIFFICULTIES[self._difficulty(data)]["size"]
        command = parse_command(text, size)
        if command is None:
            return Turn(_INVALID_COMMAND_TEXT, generated=True)
        kind, value = command
        if kind == "level":
            return self._select_level(data, value, rng)
        status = data.get("status") or "ready"
        if status in ("won", "stopped"):
            return self._terminal_turn(status)
        if kind == "undo":
            return self._undo(data)
        if kind == "reset":
            return self._reset(data, rng)
        if kind == "tile":
            return self._move(data, "tile", value)
        return self._move(data, "cell", value)

    def _terminal_turn(self, status):
        if status == "won":
            return Turn(
                "这一局数字华容道已经过关啦，想再玩可以点“再来一局”重新洗牌；"
                "新一局首步前还能选难度。这一步没有改动棋盘。",
                generated=True,
            )
        return Turn(
            "这一局数字华容道已经收起来了，想继续可以点“再来一局”重新洗牌。这一步没有改动棋盘。",
            generated=True,
        )

    def _select_level(self, data, target, rng):
        """Switch difficulty only before the first successful slide.

        The clock is untouched, ``rng`` deals a fresh board for the target
        level, and every level's best time and best moves survive.  The
        difficulty locks on the first legal slide (or as soon as the round is
        no longer ready).
        """
        current = self._difficulty(data)
        moves = data.get("moves")
        moves = moves if type(moves) is int and moves >= 0 else 0
        status = data.get("status") or "ready"
        locked = (moves > 0 or data.get("started_at") is not None or status != "ready")
        if locked:
            if status != "ready":
                return Turn(
                    f"这一局已经结束，「{difficulty_name(current)}」难度已锁定，不能再切换；"
                    "点“再来一局”会沿用当前难度开始新一局，新一局首步前可以再换难度。这一步没有改动棋盘。",
                    generated=True,
                )
            size = DIFFICULTIES[current]["size"]
            return Turn(
                f"难度已经锁定在「{difficulty_name(current)}」（{size}×{size}）了："
                "第一步滑动之后就不能再换；这一局结束后点“再来一局”会沿用当前难度，"
                "新一局首步前可以再换。这一步没有改动棋盘。",
                generated=True,
            )
        if target == current:
            size = DIFFICULTIES[current]["size"]
            return Turn(
                f"当前已经是「{difficulty_name(current)}」难度（{size}×{size}），盘面没有变化。"
                "首步前可以随时换一档。",
                generated=True,
            )
        best_times = _normalize_best_times(data.get("best_times"))
        best_moves = _normalize_best_moves(data.get("best_moves"))
        fresh = self._fresh_state(target, best_times, best_moves, rng)
        data.clear()
        data.update(fresh)
        seq = self._next_seq(data)
        data["last_event"] = {
            "seq": seq,
            "type": "level",
            "difficulty": target,
            "size": DIFFICULTIES[target]["size"],
        }
        size = DIFFICULTIES[target]["size"]
        return Turn(
            f"已切换到「{difficulty_name(target)}」难度（{size}×{size}，{size * size - 1} 个数字），"
            "重新洗好了一盘。还没有开始计时，第一步滑动后锁定难度；三档最佳成绩都保留着。",
            "playful", generated=True,
        )

    def _move(self, data, kind, target):
        difficulty = self._difficulty(data)
        size = DIFFICULTIES[difficulty]["size"]
        total = size * size - 1
        board = data["board"]
        blank = board.index(0)
        if kind == "cell":
            row, col = target
            index = row * size + col
            if board[index] == 0:
                return Turn(
                    "空格本身不用点：点它上下左右紧挨着的数字，或者按方向键 / WASD，就能把数字滑进来。"
                    "这一步没有改动棋盘。",
                    generated=True,
                )
        else:
            try:
                index = board.index(target)
            except ValueError:
                return Turn(f"棋盘上没有数字 {target}，这一步没有改动棋盘。", generated=True)
        tile = board[index]
        if not _is_adjacent(index, blank, size):
            row, col = divmod(index, size)
            return Turn(
                f"数字 {tile}（{position(row, col)}）现在不和空格相邻，滑不动它；"
                "只能滑动空格上下左右紧挨着的数字。这一步没有改动棋盘。",
                generated=True,
            )

        status = data.get("status") or "ready"
        moves = data.get("moves")
        moves = moves if type(moves) is int and moves >= 0 else 0
        started_at = data.get("started_at")
        first = started_at is None and moves == 0 and status == "ready"

        raw_history = data.get("history")
        history = list(raw_history) if isinstance(raw_history, list) else []
        history.append({"board": list(board), "moves": moves})
        if len(history) > UNDO_LIMIT:
            del history[:-UNDO_LIMIT]

        # Swap the tile with the blank (only ever an orthogonal neighbour).
        board[blank], board[index] = board[index], board[blank]
        data["difficulty"] = difficulty
        data["size"] = size
        data["board"] = board
        data["blank"] = index
        data["history"] = history
        data["moves"] = moves + 1
        data["hint"] = None
        data["ended_at"] = None
        data.setdefault("paused_at", None)
        data["best_times"] = _normalize_best_times(data.get("best_times"))
        data["best_moves"] = _normalize_best_moves(data.get("best_moves"))
        data["new_best"] = False
        data["new_best_time"] = False
        data["new_best_moves"] = False
        if started_at is None:
            data["started_at"] = float(self._clock())
            data["status"] = "playing"
        elif status == "ready":
            data["status"] = "playing"

        if board == solved_board(size):
            return self._win(data, tile, index, blank, first=first)

        seq = self._next_seq(data)
        data["last_event"] = {
            "seq": seq,
            "type": "move",
            "tile": tile,
            "from": _coord(index, size),
            "to": _coord(blank, size),
        }
        direction = _direction_word(index, blank, size)
        lead = "第一步成功滑动，计时开始：" if first else ""
        return Turn(
            f"{lead}把数字 {tile} 向{direction}滑入空格。"
            f"已归位 {self._count_correct(board, size)}/{total}，"
            f"已走 {moves + 1} 步，用时 {self._elapsed(data)} 秒。",
            "playful", generated=True,
        )

    def _undo(self, data):
        raw_history = data.get("history")
        if not isinstance(raw_history, list) or not raw_history:
            return Turn("还没有可以撤销的步骤。这一步没有改动棋盘。", generated=True)
        history = list(raw_history)
        snapshot = history.pop()
        difficulty = self._difficulty(data)
        size = DIFFICULTIES[difficulty]["size"]
        total = size * size
        previous_board = snapshot.get("board") if isinstance(snapshot, dict) else None
        previous_moves = snapshot.get("moves") if isinstance(snapshot, dict) else None
        if (not isinstance(previous_board, list) or len(previous_board) != total
                or any(type(value) is not int or not 0 <= value < total for value in previous_board)
                or sorted(previous_board) != list(range(total))
                or type(previous_moves) is not int or previous_moves < 0):
            return Turn(
                "这一步的撤销记录不完整，没有生效。可以点“重新洗牌”重开这一盘。",
                generated=True,
            )
        board = data["board"]
        current_blank = board.index(0)
        previous_blank = previous_board.index(0)
        # The tile that was last slid now sits on the previous blank cell; undo
        # sends it back from there to the current blank cell.
        tile = board[previous_blank]
        data["difficulty"] = difficulty
        data["size"] = size
        data["board"] = list(previous_board)
        data["blank"] = previous_blank
        data["history"] = history
        data["moves"] = previous_moves
        data["hint"] = None
        seq = self._next_seq(data)
        data["last_event"] = {
            "seq": seq,
            "type": "undo",
            "tile": tile,
            "from": _coord(previous_blank, size),
            "to": _coord(current_blank, size),
        }
        return Turn(
            f"撤销了上一步：数字 {tile} 退回了原位。已归位 {self._count_correct(data['board'], size)}/{total - 1}，"
            f"当前计为 {previous_moves} 步，用时 {self._elapsed(data)} 秒。",
            "playful", generated=True,
        )

    def _reset(self, data, rng):
        """Reshuffle the current level into a fresh ready board, keeping records."""
        difficulty = self._difficulty(data)
        size = DIFFICULTIES[difficulty]["size"]
        best_times = _normalize_best_times(data.get("best_times"))
        best_moves = _normalize_best_moves(data.get("best_moves"))
        fresh = self._fresh_state(difficulty, best_times, best_moves, rng)
        data.clear()
        data.update(fresh)
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "reset"}
        return Turn(
            f"已经重新洗牌，还是「{difficulty_name(difficulty)}」{size}×{size}：步数和计时都清零，"
            "回到待开始状态；三档最佳成绩保留。首步前还可以换难度。",
            "playful", generated=True,
        )

    # -------------------------------------------------------------------- hint
    def _legal_moves(self, board, size):
        """Allowlisted list of the tiles that can currently slide into the blank."""
        blank = board.index(0)
        return [
            {"row": index // size, "col": index % size, "tile": board[index]}
            for index in neighbors_of(blank, size)
        ]

    def _propose_hint(self, data):
        """Pick one legal next slide, honestly ranked by likely usefulness."""
        size = DIFFICULTIES[self._difficulty(data)]["size"]
        board = data["board"]
        blank = board.index(0)
        blank_row, blank_col = divmod(blank, size)
        candidates = []
        for order, index in enumerate(neighbors_of(blank, size)):
            tile = board[index]
            row, col = divmod(index, size)
            home_row, home_col = divmod(tile - 1, size)
            was_home = index == tile - 1
            goes_home = blank == tile - 1
            distance_before = abs(row - home_row) + abs(col - home_col)
            distance_after = abs(blank_row - home_row) + abs(blank_col - home_col)
            if goes_home and not was_home:
                rank = 0
            elif not was_home and distance_after < distance_before:
                rank = 1
            elif not was_home and distance_after == distance_before:
                rank = 2
            elif not was_home:
                rank = 3
            else:
                rank = 4
            candidates.append({
                "rank": rank, "order": order, "index": index, "tile": tile,
                "row": row, "col": col, "home_row": home_row, "home_col": home_col,
            })
        if not candidates:
            return None
        best_rank = min(item["rank"] for item in candidates)
        pool = sorted((item for item in candidates if item["rank"] == best_rank),
                      key=lambda item: item["order"])
        hint_count = data.get("hint_count")
        hint_count = hint_count if type(hint_count) is int and hint_count >= 0 else 0
        chosen = pool[hint_count % len(pool)]
        tile = chosen["tile"]
        direction = _direction_word(chosen["index"], blank, size)
        target = position(chosen["home_row"], chosen["home_col"])
        rank = chosen["rank"]
        if rank == 0:
            kind = "home"
            text = f"建议把数字 {tile} 向{direction}滑入空格，它就能一步归位到{target}。"
        elif rank == 1:
            kind = "closer"
            text = f"建议先把数字 {tile} 向{direction}滑入空格：它离目标格（{target}）更近一步。"
        elif rank == 2:
            kind = "space"
            text = (f"建议先把数字 {tile} 向{direction}滑入空格，给后面的归位腾出位置；"
                    "这一步离目标格没有更近，并不保证最优。")
        elif rank == 3:
            kind = "detour"
            text = (f"可以先试着把数字 {tile} 向{direction}滑入空格：它离目标格会暂时远一步，"
                    "只是换条路腾挪，不保证最优。")
        else:
            kind = "make_room"
            text = (f"此时相邻的数字都已归位；如果一定要走，只能先把数字 {tile} 向{direction}滑入空格，"
                    "让它暂时离开原位（不保证更优）。")
        return {
            "tile": tile,
            "row": chosen["row"],
            "col": chosen["col"],
            "to_row": blank_row,
            "to_col": blank_col,
            "kind": kind,
            "text": text,
        }

    def hint(self, data):
        """Suggest a legal next slide without touching the board or records.

        Writes ``hint`` (and a ``hint`` event) so the page can highlight the
        tile; the move counter, clock, history and bests are untouched and the
        hint never starts the timer or locks the level.
        """
        if not isinstance(data, dict) or not self._data_ok(data):
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        status = data.get("status")
        if status == "won":
            return Turn(
                "这一局已经过关啦，不需要提示了；点“再来一局”可以继续挑战。这一步没有改动棋盘。",
                generated=True,
            )
        if status == "stopped":
            return Turn(
                "这一局已经收起来了，点“再来一局”重新洗牌后再要提示吧。这一步没有改动棋盘。",
                generated=True,
            )
        proposal = self._propose_hint(data)
        if proposal is None:
            return Turn("现在没有可以滑动的数字，给不出提示。这一步没有改动棋盘。", generated=True)
        hint_count = data.get("hint_count")
        hint_count = hint_count if type(hint_count) is int and hint_count >= 0 else 0
        data["hint"] = proposal
        data["hint_count"] = hint_count + 1
        seq = self._next_seq(data)
        size = DIFFICULTIES[self._difficulty(data)]["size"]
        data["last_event"] = {
            "seq": seq,
            "type": "hint",
            "tile": proposal["tile"],
            "from": _coord(proposal["row"] * size + proposal["col"], size),
            "to": _coord(proposal["to_row"] * size + proposal["to_col"], size),
        }
        return Turn(
            f"提示：{proposal['text']}这是按当前位置和目标格距离给的建议，不保证最优；"
            "棋盘没有变化，不计步也不计时。",
            "curious", generated=True,
        )

    # ---------------------------------------------------------------- endings
    def _win(self, data, tile, from_index, to_index, first=False):
        data["status"] = "won"
        data["ended_at"] = float(self._clock())
        data["hint"] = None
        difficulty = self._difficulty(data)
        size = DIFFICULTIES[difficulty]["size"]
        total = size * size - 1
        elapsed = self._elapsed(data)
        moves = data.get("moves")
        moves = moves if type(moves) is int and moves >= 0 else 0
        best_times = _normalize_best_times(data.get("best_times"))
        best_moves = _normalize_best_moves(data.get("best_moves"))

        record_time = max(MIN_BEST_TIME, elapsed)
        new_best_time = (
            record_time <= MAX_BEST_TIME
            and (best_times[difficulty] is None or record_time < best_times[difficulty])
        )
        if new_best_time:
            best_times[difficulty] = record_time
        new_best_moves = (
            MIN_BEST_MOVES <= moves <= MAX_BEST_MOVES
            and (best_moves[difficulty] is None or moves < best_moves[difficulty])
        )
        if new_best_moves:
            best_moves[difficulty] = moves
        new_best = new_best_time or new_best_moves
        data["best_times"] = best_times
        data["best_moves"] = best_moves
        data["new_best"] = new_best
        data["new_best_time"] = new_best_time
        data["new_best_moves"] = new_best_moves

        seq = self._next_seq(data)
        event = {
            "seq": seq,
            "type": "win",
            "tile": tile,
            "from": _coord(from_index, size),
            "to": _coord(to_index, size),
            "new_best": new_best,
            "new_best_time": new_best_time,
            "new_best_moves": new_best_moves,
            "moves": moves,
            "elapsed": elapsed,
        }
        data["last_event"] = event
        name = difficulty_name(difficulty)
        line = self._record_line(name, best_times[difficulty], best_moves[difficulty],
                                 new_best_time, new_best_moves)
        return Turn(
            f"过关！「{name}」{size}×{size} 的 {total} 个数字全部归位，用时 {elapsed} 秒、{moves} 步。"
            f"{line}点“再来一局”可以继续挑战，新一局首步前还能换一档难度。",
            "impressed", True, "puzzle_win", generated=True,
        )

    @staticmethod
    def _record_line(name, best_time, best_moves, new_best_time, new_best_moves):
        """One honest sentence about how this win compares with the records."""
        records = []
        if best_time is not None:
            records.append(f"最佳用时 {best_time} 秒")
        if best_moves is not None:
            records.append(f"最佳步数 {best_moves} 步")
        if new_best_time or new_best_moves:
            fresh = []
            if new_best_time and best_time is not None:
                fresh.append(f"最佳用时 {best_time} 秒")
            if new_best_moves and best_moves is not None:
                fresh.append(f"最佳步数 {best_moves} 步")
            return f"刷新了「{name}」{'、'.join(fresh)}！"
        if records:
            return f"「{name}」{'、'.join(records)}，本局还没有刷新纪录。"
        return f"「{name}」暂时还没有可用的最佳纪录。"

    def concede(self, data):
        """End the round voluntarily as ``stopped``; never writes any record."""
        if not isinstance(data, dict):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", True, "stopped", generated=True)
        status = data.get("status")
        if status == "stopped":
            return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)
        if status == "won":
            return Turn(
                "这局数字华容道已经过关啦，点“再来一局”可以继续挑战。",
                "relaxed", True, "puzzle_win", generated=True,
            )
        if not self._data_ok(data):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", True, "stopped", generated=True)
        data["hint"] = None
        data["status"] = "stopped"
        if data.get("started_at") is not None:
            data["ended_at"] = float(self._clock())
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "stopped"}
        return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)

    def _stopped_facts(self, data):
        difficulty = self._difficulty(data)
        size = DIFFICULTIES[difficulty]["size"]
        total = size * size - 1
        correct = self._count_correct(data.get("board"), size)
        if data.get("started_at") is None:
            return (
                f"这一局数字华容道先收在这里：还没有开始计时，已归位 {correct}/{total}。"
                "想继续时点“再来一局”，下一局会重新洗牌。"
            )
        moves = data.get("moves")
        moves = moves if type(moves) is int and moves >= 0 else 0
        return (
            f"这一局数字华容道先收在这里：「{difficulty_name(difficulty)}」{size}×{size}，"
            f"用时 {self._elapsed(data)} 秒、已走 {moves} 步，已归位 {correct}/{total}。"
            "想继续时点“再来一局”，下一局会沿用当前难度并保留各档最佳成绩。"
        )

    # ------------------------------------------------------------- text/copy
    def opening(self, data):
        difficulty = self._difficulty(data) if isinstance(data, dict) else DEFAULT_DIFFICULTY
        name = difficulty_name(difficulty)
        size = DIFFICULTIES[difficulty]["size"]
        total = size * size - 1
        return Turn(
            f"数字华容道开始啦：现在摆好的是「{name}」难度，{size}×{size} 棋盘、{total} 个数字和一个空格。"
            "点按空格上下左右相邻的数字，它就会滑进空格；也可以按方向键或 WASD，把对应方向相邻的数字移入空格，"
            "或在棋盘上朝数字要滑动的方向轻扫。把 1 到 "
            f"{total} 从左到右、从上到下排好，空格留在右下角，就过关了。"
            "第一下成功滑动后才开始计时并锁定难度；首步前可以切换难度——轻松 3×3、经典 4×4、挑战 5×5，"
            "三档各自记住最佳用时和最佳步数。走错了可以撤销；卡住了可以在“更多”里要提示或结束本局。",
            "playful", generated=True,
        )

    def instructions(self, data):
        difficulty = self._difficulty(data) if isinstance(data, dict) else DEFAULT_DIFFICULTY
        name = difficulty_name(difficulty)
        size = DIFFICULTIES[difficulty]["size"]
        total = size * size - 1
        return (
            "数字华容道是单人滑块拼图：N×N 棋盘上有 1..N²-1 共 N²-1 个数字块和一个空格（0 表示空格），"
            "目标是把数字按行优先排成 1、2、…、N²-1，空格留在右下角。三档难度：轻松 3×3（8 个数字，洗牌 60 次合法滑动）、"
            "经典 4×4（15 个数字，默认难度，洗牌 160 次）、挑战 5×5（24 个数字，洗牌 260 次）；"
            f"当前难度为「{name}」，{size}×{size}、{total} 个数字。"
            "每个新盘都从已完成盘面出发，用服务端随机数做若干次合法滑动（不立即原路退回）来打乱，并保证结果不是已完成态；"
            "每次只交换空格与上下左右相邻的数字，所以盘盘必有解，绝不会出现无解状态。"
            "网页只通过 api.move 提交 JSON：{\"row\":r,\"col\":c} 点按第 r 行第 c 列（0 起）的格子（必须与空格相邻）；"
            "{\"tile\":value} 滑动指定数字（必须与空格相邻）；也可写成 {\"action\":\"move\",\"row\":r,\"col\":c} 或 "
            "{\"action\":\"move\",\"tile\":value}（action 可换成 type/op，move 可写成 slide/click）；"
            "{\"action\":\"undo\"} 撤销上一步；{\"action\":\"reset\"} 重新洗牌当前难度；"
            "{\"action\":\"level\",\"value\":\"easy\"|\"classic\"|\"expert\"} 在首步前切换难度。"
            "row/col 必须是范围内的普通整数，tile 必须是 1..N²-1 的普通整数；布尔、浮点、字符串、越界、"
            "非相邻数字、点空格本身、未知动作、额外字段、冲突的动作字段和坏 JSON 都会被忽略，"
            "不改变任何字段、不消耗随机数。"
            "难度只在 ready 阶段（还没有成功滑动过）可切换：切换会按新难度重新发一盘待解决的盘面，"
            "不累加步数、不开始计时、保留各档最佳纪录；同档切换只返回说明不改盘面；第一次合法滑动后锁定难度，"
            "之后的 level 操作只返回说明、不改任何状态。第一个合法滑动开始计时（started_at 取服务端注入时钟，"
            "status 变 playing），之后每次合法滑动 moves 加 1。数字按行优先全部归位且空格在右下角即过关，"
            "outcome 为 puzzle_win；卡住可在“更多”里结束本局，outcome 为 stopped。"
            f"undo 保留最近 {UNDO_LIMIT} 步历史：撤销把棋盘、空格和步数恢复成上一步之前并清掉提示，"
            "不停止计时、不减用时；没有可撤销步骤、暂停中、已胜利或已结束时撤销会被拒绝且不改状态。"
            "reset 按当前难度重新洗牌：步数、计时、历史清零并回到 ready（首步前仍可换难度），保留各档最佳；"
            "已结束的局不能 reset，用“再来一局”。"
            "计时：elapsed 是从 started_at 到当前（或 ended_at / paused_at）的整数秒；"
            "暂停时 on_pause 记录 paused_at 冻结计时，恢复时 on_resume 把暂停时长顺延到 started_at 并清除 paused_at；"
            "重复、乱序、非法的暂停/恢复通知都安全无害，缺 paused_at 的旧数据照常计算。"
            "最佳纪录：每个难度分别保存 best_times（整数秒，1–86400）与 best_moves（整数步，1–100000），无成绩为 None。"
            "只有过关才可能刷新纪录：用时取 max(1, elapsed)，严格小于旧值（或首次）才更新 best_times；"
            "步数严格小于旧值（或首次）才更新 best_moves；过关时 public 的 new_best / new_best_time / new_best_moves "
            "与 last_event 会标记刷新情况。暂停、撤销、reset、未过关与主动结束（stopped）都不写入也不改变最佳纪录。"
            "“再来一局”restart 只从 previous_view 读取白名单字段：合法 difficulty（普通字符串 easy/classic/expert，"
            "否则回退 classic）以及每档最佳纪录（优先读 difficulties 列表每项的 best_time/best_moves，"
            "其次兼容 best_times 与 best_moves_by_difficulty 映射）；纪录必须是范围内的非 bool 整数，非法项按无成绩处理；"
            "盘面、步数、名称等其它字段一律不信任。"
            "hint 不改棋盘、不计步、不开始计时：从与空格相邻的数字里优先挑能一步归位的，其次挑离目标格"
            "（曼哈顿距离）更近的，再其次挑不挪开已归位数字的腾挪步；文案会如实说明“不保证最优/可能暂时更远”，"
            "给出的永远是当前合法可滑的下一步。提示写入 public.hint（tile/row/col/to_row/to_col/kind/text）"
            "并记入 last_event，下一次合法操作或撤销会清除它。"
            "public 显式白名单：size、difficulty、difficulty_name、board（N×N，0=空格）、blank{row,col}、"
            "legal（可滑数字列表）、correct、total、moves、elapsed、started、started_at、status"
            "（ready/playing/won/stopped）、finished、outcome、undo_available、hint、last_move、best_time、best_moves、"
            "best_times、best_moves_by_difficulty、difficulties（每档 id/name/size/best_time/best_moves）、"
            "new_best、new_best_time、new_best_moves、last_event（seq/type 及本次动作的安全字段）。"
            "内部 history、洗牌日志与随机数状态绝不公开。"
        )

    def describe_action(self, data, text):
        size = DIFFICULTIES[self._difficulty(data) if isinstance(data, dict) else DEFAULT_DIFFICULTY]["size"]
        command = parse_command(text, size)
        if command is None:
            return "尝试执行无效的数字华容道操作（已忽略）"
        kind, value = command
        state = data if isinstance(data, dict) else {}
        status = state.get("status") or "ready"
        moves = state.get("moves")
        moves = moves if type(moves) is int and moves >= 0 else 0
        locked = (moves > 0 or state.get("started_at") is not None or status != "ready")
        if kind == "level":
            level_size = DIFFICULTIES[value]["size"]
            label = f"「{difficulty_name(value)}」{level_size}×{level_size}"
            if locked:
                return "尝试在难度锁定后切换难度（没有生效）"
            if self._difficulty(state) == value:
                return f"确认继续使用{label}难度（棋盘没有变化）"
            return f"切换到{label}难度"
        if kind == "undo":
            if status in ("won", "stopped"):
                return "尝试在结束后撤销（没有生效）"
            if not isinstance(state.get("history"), list) or not state.get("history"):
                return "尝试撤销（没有可撤销的步骤）"
            return "撤销上一步"
        if kind == "reset":
            if status in ("won", "stopped"):
                return "尝试在结束后重新洗牌（没有生效）"
            return "重新洗牌当前难度"
        board = state.get("board")
        valid_board = (isinstance(board, list) and len(board) == size * size
                       and all(type(item) is int for item in board))
        if kind == "move":
            row, col = value
            here = position(row, col)
            if valid_board:
                tile = board[row * size + col]
                if tile == 0:
                    return f"点了{here}的空格（棋盘没有变化）"
                if status in ("won", "stopped"):
                    return f"尝试在结束后滑动数字 {tile}（没有生效）"
                blank = board.index(0) if 0 in board else -1
                if not _is_adjacent(row * size + col, blank, size):
                    return f"尝试滑动{here}的数字 {tile}（不与空格相邻，没有生效）"
                return f"把{here}的数字 {tile} 滑入空格"
            return f"点按{here}"
        tile = value
        if valid_board and tile in board:
            index = board.index(tile)
            row, col = divmod(index, size)
            here = position(row, col)
            if status in ("won", "stopped"):
                return f"尝试在结束后滑动数字 {tile}（没有生效）"
            blank = board.index(0) if 0 in board else -1
            if not _is_adjacent(index, blank, size):
                return f"尝试滑动{here}的数字 {tile}（不与空格相邻，没有生效）"
            return f"把{here}的数字 {tile} 滑入空格"
        return f"尝试滑动数字 {tile}"

    def scene_details(self, view):
        if not isinstance(view, dict):
            return None
        difficulty = resolve_difficulty(view.get("difficulty"))
        size = DIFFICULTIES[difficulty]["size"]
        total = size * size - 1
        default_correct = self._count_correct_from_view(view.get("board"), size)
        correct = self._view_int(view, "correct", default_correct)
        correct = max(0, min(total, correct))
        moves = max(0, self._view_int(view, "moves", 0))
        elapsed = max(0, self._view_int(view, "elapsed", 0))
        status = view.get("status") if view.get("status") in STATUSES else "unknown"
        outcome = view.get("outcome") if isinstance(view.get("outcome"), str) else ""
        event = view.get("last_event") if isinstance(view.get("last_event"), dict) else {}
        last_action = self._event_summary(event)

        best_times, best_moves = _previous_records(view)
        best_time = view.get("best_time")
        best_time = best_time if _valid_best_time(best_time) else best_times[difficulty]
        best_moves_value = view.get("best_moves")
        best_moves_value = (best_moves_value if _valid_best_moves(best_moves_value)
                            else best_moves[difficulty])
        new_best_time = status == "won" and view.get("new_best_time") is True and best_time is not None
        new_best_moves = status == "won" and view.get("new_best_moves") is True and best_moves_value is not None
        new_best = status == "won" and (new_best_time or new_best_moves or view.get("new_best") is True)

        hint = view.get("hint")
        if isinstance(hint, dict) and isinstance(hint.get("text"), str) and hint.get("text"):
            hint_text = hint["text"]
        elif type(hint) is int and hint >= 1:
            hint_text = f"建议先把数字 {hint} 移向目标格"
        else:
            hint_text = ""

        name = difficulty_name(difficulty)
        head = f"数字华容道（{size}×{size}，「{name}」）"
        if status == "won":
            summary = f"{head}：过关！{total} 个数字全部归位，用时 {elapsed} 秒、{moves} 步。"
            if new_best_time or new_best_moves:
                fresh = []
                if new_best_time:
                    fresh.append(f"最佳用时 {best_time} 秒")
                if new_best_moves:
                    fresh.append(f"最佳步数 {best_moves_value} 步")
                summary += f"刷新了「{name}」{'、'.join(fresh)}。"
            elif best_time is not None or best_moves_value is not None:
                current = []
                if best_time is not None:
                    current.append(f"最佳用时 {best_time} 秒")
                if best_moves_value is not None:
                    current.append(f"最佳步数 {best_moves_value} 步")
                summary += f"「{name}」{'、'.join(current)}未刷新。"
        elif status == "stopped":
            summary = f"{head}：已主动结束本局，已归位 {correct}/{total}，用时 {elapsed} 秒、已走 {moves} 步。"
        elif status == "ready":
            summary = f"{head}：尚未开始计时，已归位 {correct}/{total}，已走 {moves} 步。"
        else:
            summary = f"{head}：已归位 {correct}/{total}，已走 {moves} 步、用时 {elapsed} 秒。"
        if status in ("ready", "playing") and last_action:
            summary += f"最近动作：{last_action}。"
        if hint_text and status in ("ready", "playing"):
            summary += f"提示：{hint_text}"
        return {
            "game": "数字华容道",
            "summary": summary,
            "progress": f"{correct}/{total}",
            "correct": correct,
            "total": total,
            "size": size,
            "difficulty": difficulty,
            "difficulty_name": name,
            "moves": moves,
            "elapsed": elapsed,
            "status": status,
            "outcome": outcome,
            "best_time": best_time,
            "best_moves": best_moves_value,
            "new_best": new_best,
            "new_best_time": new_best_time,
            "new_best_moves": new_best_moves,
            "last_action": last_action,
            "hint": hint_text,
        }

    @staticmethod
    def _event_summary(event):
        if not isinstance(event, dict):
            return ""
        kind = event.get("type")
        tile = event.get("tile") if type(event.get("tile")) is int else None
        if kind == "start":
            return "尚未开始"
        if kind == "move" and tile is not None:
            return f"把数字 {tile} 滑入空格"
        if kind == "undo" and tile is not None:
            return f"撤销上一步，数字 {tile} 退回原位"
        if kind == "reset":
            return "重新洗牌当前难度"
        if kind == "level":
            level = event.get("difficulty")
            if type(level) is str and level in DIFFICULTIES:
                return f"切换到「{difficulty_name(level)}」{DIFFICULTIES[level]['size']}×{DIFFICULTIES[level]['size']} 难度"
            return "切换难度"
        if kind == "hint" and tile is not None:
            return f"提示把数字 {tile} 滑入空格"
        if kind == "win":
            suffix = f"（最后一手是数字 {tile}）" if tile is not None else ""
            return f"全部数字归位，过关成功{suffix}"
        if kind == "stopped":
            return "主动结束了本局"
        return ""

    # ----------------------------------------------------------------- helpers
    def _difficulty(self, data):
        """Resolve the stored level; a state whose ``size`` disagrees falls back."""
        if not isinstance(data, dict):
            return DEFAULT_DIFFICULTY
        difficulty = resolve_difficulty(data.get("difficulty"))
        size = data.get("size")
        if size is not None and size != DIFFICULTIES[difficulty]["size"]:
            return DEFAULT_DIFFICULTY
        return difficulty

    @staticmethod
    def _view_board(source, size):
        """Copy the stored flat board when it is a faithful permutation, else solved."""
        total = size * size
        raw = source.get("board") if isinstance(source, dict) else None
        if (isinstance(raw, list) and len(raw) == total
                and all(type(value) is int for value in raw)
                and sorted(raw) == list(range(total))):
            return list(raw)
        return solved_board(size)

    @staticmethod
    def _count_correct(board, size):
        """How many non-blank tiles currently sit on their home cell."""
        if not isinstance(board, list) or len(board) != size * size:
            return 0
        correct = 0
        for index, tile in enumerate(board):
            if 0 < tile < size * size and tile == index + 1:
                correct += 1
        return correct

    def _count_correct_from_view(self, board, size):
        """Count correct tiles from a nested public board (or a flat one)."""
        if not isinstance(board, list):
            return 0
        flat = []
        for row in board:
            if isinstance(row, list):
                flat.extend(row)
            else:
                flat.append(row)
        return self._count_correct(flat, size)

    def _elapsed(self, data):
        if not isinstance(data, dict):
            return 0
        started_at = data.get("started_at")
        if not _is_timestamp(started_at):
            return 0
        paused_at = data.get("paused_at")
        ended_at = data.get("ended_at")
        if _is_timestamp(paused_at) and float(paused_at) >= float(started_at):
            # A live pause marker is the cutoff: elapsed stays frozen while the
            # room is paused and even if the round ends before a resume arrives.
            cutoff = paused_at
        elif _is_timestamp(ended_at):
            cutoff = ended_at
        elif data.get("status") in ("won", "stopped"):
            cutoff = started_at
        else:
            cutoff = self._clock()
        try:
            return max(0, int(float(cutoff) - float(started_at)))
        except (TypeError, ValueError, OverflowError):
            return 0

    @staticmethod
    def _outcome(status):
        return {"won": "puzzle_win", "stopped": "stopped"}.get(status, "")

    @staticmethod
    def _next_seq(data):
        current = data.get("event_seq")
        current = current if type(current) is int and current >= 0 else 0
        data["event_seq"] = current + 1
        return current + 1

    def _data_ok(self, data):
        """Structural check of the private state; never raises on junk input."""
        if not isinstance(data, dict):
            return False
        raw_difficulty = data.get("difficulty")
        if raw_difficulty is not None and (
            type(raw_difficulty) is not str or raw_difficulty not in DIFFICULTIES
        ):
            return False
        difficulty = resolve_difficulty(raw_difficulty)
        size = DIFFICULTIES[difficulty]["size"]
        total = size * size
        stored_size = data.get("size")
        if stored_size is not None and (type(stored_size) is not int or stored_size != size):
            return False
        board = data.get("board")
        if not isinstance(board, list) or len(board) != total:
            return False
        if any(type(value) is not int or not 0 <= value < total for value in board):
            return False
        if sorted(board) != list(range(total)):
            return False
        # Every board dealt by _shuffle is solvable; a permutation of the wrong
        # parity can never have come from legal slides, so it is a broken state.
        if not is_solvable(board, size):
            return False
        blank = data.get("blank")
        if blank is not None and (type(blank) is not int or blank != board.index(0)):
            return False
        status = data.get("status")
        if status is not None and status not in STATUSES:
            return False
        moves = data.get("moves")
        if moves is not None and (type(moves) is not int or moves < 0):
            return False
        for key in ("started_at", "ended_at", "paused_at"):
            value = data.get(key)
            if value is not None and not _is_timestamp(value):
                return False
        history = data.get("history")
        if history is not None:
            if not isinstance(history, list) or len(history) > UNDO_LIMIT:
                return False
            for entry in history:
                if not isinstance(entry, dict):
                    return False
                snapshot = entry.get("board")
                snapshot_moves = entry.get("moves")
                if not isinstance(snapshot, list) or len(snapshot) != total:
                    return False
                if any(type(value) is not int or not 0 <= value < total for value in snapshot):
                    return False
                if sorted(snapshot) != list(range(total)):
                    return False
                if not is_solvable(snapshot, size):
                    return False
                if type(snapshot_moves) is not int or snapshot_moves < 0:
                    return False
        return True

    @staticmethod
    def _view_int(view, key, default):
        value = view.get(key)
        if type(value) is int:
            return value
        if isinstance(value, float) and math.isfinite(value) and value.is_integer():
            return int(value)
        return default
