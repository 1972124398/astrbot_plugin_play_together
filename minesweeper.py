"""Server-side rules for a 9x9 minesweeper round with three difficulty levels.

Every board stays 9x9 so it fits a phone; the levels only change the number
of mines and each level keeps its own best winning time::

    easy      轻松   8 mines   (73 safe cells)
    standard  标准  10 mines   (71 safe cells, the default)
    expert    挑战  13 mines   (68 safe cells)

The browser only ever sees :meth:`MinesweeperGame.public`.  Mines are laid out
lazily on the first successful reveal, so the opening click and its whole 3x3
neighbourhood (clipped at the edges) are guaranteed to be safe.  Until the
round has truly ended (a mine was hit, or every safe cell was cleared) the
public projection never exposes a mine position.

Web moves are tiny JSON objects with a strict allowlist::

    {"action": "reveal", "index": 40}   # open a covered cell
    {"action": "flag", "index": 40}     # place / remove a flag
    {"action": "chord", "index": 40}    # expand a revealed number
    {"action": "level", "value": "easy" | "standard" | "expert"}

``index`` is a row-major integer from 0 to 80.  ``type`` or ``op`` may be used
instead of ``action``.  A ``level`` payload is only honoured while the round is
still ``ready`` (no successfully revealed cell yet): it never starts the
clock, never consumes randomness, never counts as a move and resets the
unstarted board while keeping every difficulty's recorded best time.  Once the
first cell has been revealed the difficulty is locked and later ``level``
payloads only get an explanatory message.  Anything else is ignored without
touching rule state or consuming randomness.  The hint button of the shared
room UI calls :meth:`MinesweeperGame.hint`, which marks one definitely safe
covered cell and never opens it.

``data["best_times"]`` maps each difficulty id to the integer number of
seconds of its best completed win (or ``None``).  Only a win can write a
record; restart/again reads only a plain, known ``difficulty`` id and the
whitelisted, range-checked ``best_times`` mapping from the previous public
view: a valid previous difficulty (easy/standard/expert) is kept, while
missing, legacy or invalid values fall back to ``standard``.

The game also overrides the optional :meth:`Game.on_pause` /
:meth:`Game.on_resume` room hooks.  While a started round is paused,
``data["paused_at"]`` freezes ``elapsed`` (and therefore the eventual best
time); resuming shifts ``started_at`` forward by the paused duration so time
spent in the pause menu never counts against the player.  Legacy states
without ``paused_at`` keep their old behaviour.
"""

import json
import math
import time

from .game_api import PUZZLE_GAMES, Game, Turn

ROWS = 9
COLS = 9
CELL_COUNT = ROWS * COLS

DIFFICULTIES = {
    "easy": {"id": "easy", "name": "轻松", "mines": 8},
    "standard": {"id": "standard", "name": "标准", "mines": 10},
    "expert": {"id": "expert", "name": "挑战", "mines": 13},
}
DIFFICULTY_ORDER = ("easy", "standard", "expert")
DIFFICULTY_IDS = DIFFICULTY_ORDER
DEFAULT_DIFFICULTY = "standard"

# Kept for callers and older tests that reason about the default board.
MINES = DIFFICULTIES[DEFAULT_DIFFICULTY]["mines"]
SAFE_TOTAL = CELL_COUNT - MINES

MIN_BEST_TIME = 1
MAX_BEST_TIME = 24 * 60 * 60

ACTIONS = ("reveal", "flag", "chord")
ACTION_FIELDS = ("action", "type", "op")
PAYLOAD_KEYS = frozenset((*ACTION_FIELDS, "index"))
LEVEL_ACTION = "level"
LEVEL_PAYLOAD_KEYS = frozenset((*ACTION_FIELDS, "value"))
MAX_PAYLOAD = 320

STATUSES = ("ready", "playing", "won", "lost", "stopped")
EVENT_TYPES = ("start", "reveal", "flag", "unflag", "chord", "hint", "win", "hit_mine", "stopped")


def _build_neighbors():
    table = []
    for index in range(CELL_COUNT):
        row, col = divmod(index, COLS)
        cells = []
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr == 0 and dc == 0:
                    continue
                nr, nc = row + dr, col + dc
                if 0 <= nr < ROWS and 0 <= nc < COLS:
                    cells.append(nr * COLS + nc)
        table.append(tuple(cells))
    return tuple(table)


NEIGHBORS = _build_neighbors()
SAFE_ZONES = tuple(frozenset((index, *NEIGHBORS[index])) for index in range(CELL_COUNT))


def mines_for(difficulty=DEFAULT_DIFFICULTY):
    """Mine count of a difficulty, falling back to the default board."""
    spec = DIFFICULTIES.get(difficulty) if isinstance(difficulty, str) else None
    return spec["mines"] if spec else MINES


def safe_total_for(difficulty=DEFAULT_DIFFICULTY):
    return CELL_COUNT - mines_for(difficulty)


def difficulty_name(difficulty=DEFAULT_DIFFICULTY):
    spec = DIFFICULTIES.get(difficulty) if isinstance(difficulty, str) else None
    return spec["name"] if spec else DIFFICULTIES[DEFAULT_DIFFICULTY]["name"]


def resolve_difficulty(value):
    """Return a known difficulty id; missing/unknown legacy values mean standard."""
    return value if isinstance(value, str) and value in DIFFICULTIES else DEFAULT_DIFFICULTY


def _valid_best_time(value):
    """A recorded best time is a plain (non-bool) positive integer in range."""
    return type(value) is int and MIN_BEST_TIME <= value <= MAX_BEST_TIME


def _normalize_best_times(raw):
    """Copy only valid per-difficulty records into a complete three-key mapping."""
    result = {difficulty: None for difficulty in DIFFICULTY_ORDER}
    if isinstance(raw, dict):
        for difficulty in DIFFICULTY_ORDER:
            value = raw.get(difficulty)
            if _valid_best_time(value):
                result[difficulty] = value
    return result


def _previous_best_times(previous_view):
    """Read nothing but ``best_times`` from a prior public view."""
    if not isinstance(previous_view, dict):
        return _normalize_best_times(None)
    return _normalize_best_times(previous_view.get("best_times"))


def _previous_difficulty(previous_view):
    """Read only a plain, known ``difficulty`` id from a prior public view.

    Missing values (for example 0.23.0 views), unknown ids and disguised
    lookalikes (str subclasses, objects pretending to be a level, numbers,
    bools or containers) all fall back to ``standard``.  No other field of
    the view is consulted.
    """
    if not isinstance(previous_view, dict):
        return DEFAULT_DIFFICULTY
    value = previous_view.get("difficulty")
    if type(value) is not str:
        return DEFAULT_DIFFICULTY
    return value if value in DIFFICULTIES else DEFAULT_DIFFICULTY


# The first-click 3x3 safe zone removes at most nine cells (72 remain), which
# is far above the largest difficulty.  Fail loudly at import if that changes.
_SMALLEST_SAFE_ZONE_POOL = CELL_COUNT - max(len(zone) for zone in SAFE_ZONES)
if any(not 1 <= spec["mines"] <= _SMALLEST_SAFE_ZONE_POOL for spec in DIFFICULTIES.values()):
    raise ValueError("difficulty mine count does not fit outside the first-click safe zone")


def position(index):
    """Human-readable, one-based position of a row-major cell index."""
    row, col = divmod(index, COLS)
    return f"第 {row + 1} 行第 {col + 1} 列"


def _is_index(value):
    return type(value) is int and 0 <= value < CELL_COUNT


def _is_timestamp(value):
    """A finite, non-boolean epoch-seconds value (old saves may lack it)."""
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value))


def parse_move(text):
    """Return ``(action, index)`` for a valid move payload, else ``None``.

    Accepted payloads are JSON strings or already-decoded dictionaries with
    exactly one action field from ``action`` / ``type`` / ``op`` and an
    ``index`` key holding a plain integer from 0 to 80.  Booleans, floats,
    numeric strings, unknown actions, extra fields, conflicting action fields,
    trailing text and malformed JSON are all rejected without raising.

    Difficulty selection is a separate command shape handled by
    :func:`parse_level`; ``parse_move`` never accepts it.
    """
    if isinstance(text, dict):
        payload = text
    elif isinstance(text, str):
        raw = text.strip()
        if not raw or len(raw) > MAX_PAYLOAD:
            return None
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError):
            return None
    else:
        return None

    if not isinstance(payload, dict):
        return None
    if not set(payload).issubset(PAYLOAD_KEYS):
        return None
    action_fields = [key for key in ACTION_FIELDS if key in payload]
    if len(action_fields) != 1 or "index" not in payload:
        return None
    action = payload[action_fields[0]]
    index = payload["index"]
    if not isinstance(action, str) or action not in ACTIONS:
        return None
    if not _is_index(index):
        return None
    return action, index


def parse_level(text):
    """Return a known difficulty id for a valid ``level`` payload, else ``None``.

    Accepted shape is exactly one action field (``action`` / ``type`` / ``op``)
    holding the string ``"level"`` plus a ``value`` key holding one of the
    whitelisted difficulty ids (``easy`` / ``standard`` / ``expert``).  Strings
    and already-decoded dictionaries are accepted, with the same strict JSON
    and size limits as :func:`parse_move`; anything else is rejected silently.
    """
    if isinstance(text, dict):
        payload = text
    elif isinstance(text, str):
        raw = text.strip()
        if not raw or len(raw) > MAX_PAYLOAD:
            return None
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError):
            return None
    else:
        return None

    if not isinstance(payload, dict):
        return None
    if not set(payload).issubset(LEVEL_PAYLOAD_KEYS):
        return None
    action_fields = [key for key in ACTION_FIELDS if key in payload]
    if len(action_fields) != 1 or "value" not in payload:
        return None
    if payload[action_fields[0]] != LEVEL_ACTION:
        return None
    value = payload["value"]
    if not isinstance(value, str) or value not in DIFFICULTIES:
        return None
    return value


def _event_view(event):
    """Copy only the safe, allowlisted fields of the last action event."""
    if not isinstance(event, dict):
        return {"seq": 0, "type": "start"}
    view = {
        "seq": event["seq"] if type(event.get("seq")) is int else 0,
        "type": event["type"] if event.get("type") in EVENT_TYPES else "start",
    }
    if _is_index(event.get("index")):
        view["index"] = event["index"]
    if isinstance(event.get("indices"), list):
        view["indices"] = [value for value in event["indices"] if _is_index(value)]
    if event.get("cause") in ("reveal", "chord"):
        view["cause"] = event["cause"]
    if type(event.get("flagged")) is bool:
        view["flagged"] = event["flagged"]
    if type(event.get("first")) is bool:
        view["first"] = event["first"]
    if _is_index(event.get("from")):
        view["from"] = event["from"]
    if type(event.get("new_best")) is bool:
        view["new_best"] = event["new_best"]
    return view


def _now():
    return time.time()


class MinesweeperGame(Game):
    """9x9 minesweeper with three mine counts and per-difficulty best times."""

    name = "扫雷"
    short_name = "扫雷"
    aliases = (
        "扫雷", "minesweeper", "mine sweeper", "扫雷游戏", "扫雷小游戏",
        "雷区", "排雷", "九宫扫雷",
    )
    description = (
        "9×9 的雷区有轻松 8 雷、标准 10 雷、挑战 13 雷三档难度：首击必安全，"
        "翻开数字、插旗推理，把安全格全部排完，并刷新每个难度的最佳用时。"
    )
    icon = "✹"
    category = PUZZLE_GAMES
    duration = "2–6 分钟"
    web_script = "games/minesweeper.js"
    player_roles = {"human": "用户玩家，负责翻格、插旗与排雷", "ai": "你，AI伙伴，陪玩、推理支招和聊天"}
    quick_messages = (
        ("现在局势如何？", "帮我看看当前扫雷进度和已插旗的情况，聊聊我接下来该往哪片区域推理。"),
        ("夸夸这一手", "看看我刚才这一步扫雷操作，夸夸我的判断吧。"),
        ("我有点犹豫", "这个数字周围该怎么判断有没有雷？陪我一起推理一下，但别替我翻牌。"),
        ("放松一下", "扫雷有点紧张，陪我聊两句放松一下吧。"),
    )

    def __init__(self, clock=None):
        # Tests may inject a deterministic clock; rule state stays JSON-only.
        self._clock = clock if callable(clock) else _now

    # --------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        """Start with an unplaced minefield; the first reveal consumes *rng*."""
        return self._blank_state()

    def restart(self, config, rng, previous_view):
        """Start a fresh round, keeping the previous level and valid best times.

        Only two already-public fields are read from *previous_view*: a plain,
        known ``difficulty`` id (missing, legacy or forged values fall back to
        ``standard``) and the whitelisted, range-checked ``best_times``
        mapping.  Every other value (board, mines, difficulty_name, status,
        best_time, ...) is ignored on purpose.
        """
        difficulty = _previous_difficulty(previous_view)
        return self._blank_state(difficulty, _previous_best_times(previous_view))

    @staticmethod
    def _blank_state(difficulty=DEFAULT_DIFFICULTY, best_times=None):
        difficulty = resolve_difficulty(difficulty)
        mines = mines_for(difficulty)
        return {
            "rows": ROWS,
            "cols": COLS,
            "difficulty": difficulty,
            "mines": mines,
            "mine_cells": None,
            "revealed": [False] * CELL_COUNT,
            "flagged": [False] * CELL_COUNT,
            "placed": False,
            "status": "ready",
            "started_at": None,
            "ended_at": None,
            "paused_at": None,
            "hint": None,
            "hint_count": 0,
            "moves": 0,
            "exploded": None,
            "best_times": _normalize_best_times(best_times),
            "new_best": False,
            "event_seq": 0,
            "last_event": {"seq": 0, "type": "start"},
        }

    # ---------------------------------------------------------- room lifecycle
    def on_pause(self, data, now):
        """Freeze a started round's clock at *now* while the room is paused.

        Only a non-terminal round whose first reveal has already started the
        timer is marked; a ready round, a finished/stopped round, an already
        paused round and an invalid ``now`` are left untouched.  The first
        pause timestamp wins so repeated pause notifications are idempotent.
        """
        if not isinstance(data, dict):
            return
        if data.get("status") in ("won", "lost", "stopped"):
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
        """Resume a paused round, excluding the paused duration from elapsed.

        The pause duration (``now - paused_at``, never negative) is added to
        ``started_at`` before ``paused_at`` is cleared, so ``elapsed`` keeps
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
            # A round that ended before this resume keeps the same frozen
            # elapsed: its paused span is capped at ended_at, never at a later
            # resume timestamp.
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

        ``mine`` on each cell is ``None`` and the top-level ``all_mines`` key is
        absent until the round ends by a mine hit or a full clear.  ``ended`` is
        true only for those two endings; ``finished`` also covers a voluntary
        stop (``stopped``), which deliberately keeps the minefield hidden.
        """
        revealed = data["revealed"]
        flagged = data["flagged"]
        status = data["status"]
        ended = status in ("won", "lost")
        finished = ended or status == "stopped"
        difficulty = self._difficulty(data)
        mines = mines_for(difficulty)
        safe_total = CELL_COUNT - mines
        best_times = _normalize_best_times(data.get("best_times"))
        mine_cells = data.get("mine_cells") if data.get("placed") else None
        mine_set = set(mine_cells) if isinstance(mine_cells, list) else set()
        counts = self._mine_counts(mine_cells) if isinstance(mine_cells, list) else [0] * CELL_COUNT

        grid = []
        for index in range(CELL_COUNT):
            row, col = divmod(index, COLS)
            is_revealed = revealed[index] is True
            is_mine = index in mine_set
            grid.append({
                "index": index,
                "row": row,
                "col": col,
                "revealed": is_revealed,
                "flag": flagged[index] is True,
                "count": counts[index] if is_revealed and not is_mine else None,
                "mine": is_mine if ended else None,
            })

        flags_used = sum(1 for value in flagged if value)
        hint = data.get("hint")
        exploded = data.get("exploded")
        difficulties = [
            {
                "id": key,
                "name": DIFFICULTIES[key]["name"],
                "mines": DIFFICULTIES[key]["mines"],
                "safe_total": CELL_COUNT - DIFFICULTIES[key]["mines"],
                "best_time": best_times[key],
            }
            for key in DIFFICULTY_ORDER
        ]
        view = {
            "rows": ROWS,
            "cols": COLS,
            "difficulty": difficulty,
            "difficulty_name": difficulty_name(difficulty),
            "difficulties": difficulties,
            "mines": mines,
            "safe_total": safe_total,
            "flags_left": max(0, mines - flags_used),
            "flags_used": flags_used,
            "revealed_count": sum(1 for value in revealed if value),
            "moves": int(data.get("moves", 0)),
            "elapsed": self._elapsed(data),
            "started": data.get("started_at") is not None,
            "started_at": data.get("started_at"),
            "hint": hint if _is_index(hint) else None,
            "status": status,
            "ended": ended,
            "finished": finished,
            "outcome": self._outcome(data),
            "exploded": exploded if ended and _is_index(exploded) else None,
            "best_time": best_times[difficulty],
            "best_times": best_times,
            "new_best": status == "won" and data.get("new_best") is True,
            "grid": grid,
            "last_event": _event_view(data.get("last_event")),
        }
        if ended and isinstance(mine_cells, list):
            view["all_mines"] = sorted(value for value in mine_cells if _is_index(value))
        return view

    # ------------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        if not self._data_ok(data):
            return Turn("这局扫雷的状态还不完整，点“再来一局”重新布雷吧。", generated=True)
        level = parse_level(text)
        if level is not None:
            return self._select_level(data, level)
        parsed = parse_move(text)
        if parsed is None:
            return Turn(
                "没认出这一步操作。在棋盘上点格子翻开或插旗；格式不对、位置越界或难度值不合法的操作不会生效。",
                generated=True,
            )
        action, index = parsed
        status = data.get("status")
        if status == "stopped":
            return Turn("这一局已经收起来了，想继续点“再来一局”重新布雷吧。", generated=True)
        if status in ("won", "lost"):
            return Turn("这一局已经结束啦，想再玩可以点“再来一局”重新布雷。", generated=True)
        if action == "reveal":
            return self._reveal(data, index, rng)
        if action == "flag":
            return self._flag(data, index)
        return self._chord(data, index)

    def _select_level(self, data, target):
        """Switch difficulty only before the first successful reveal.

        The clock is untouched, ``rng`` is never called, and the unstarted
        board is re-initialised for the target difficulty from a clean slate:
        pre-game flags, hints and move counters are cleared while every
        difficulty's recorded best time survives.  The difficulty is locked as
        soon as a first cell has been revealed (or the round ended).
        """
        current = self._difficulty(data)
        locked = (
            data.get("placed") is True
            or data.get("started_at") is not None
            or data.get("status") != "ready"
        )
        if locked:
            if data.get("status") != "ready":
                return Turn(
                    f"这一局已经结束，「{difficulty_name(current)}」难度已锁定，不能再切换；"
                    f"点“再来一局”会沿用「{difficulty_name(current)}」难度开始新一局，"
                    "新一局首击前可以再换难度。这一步没有改动棋盘。",
                    generated=True,
                )
            return Turn(
                f"难度已经锁定在「{difficulty_name(current)}」（{mines_for(current)} 雷）了："
                "第一格翻开后就不能再换，这一局结束后点“再来一局”会沿用当前难度，"
                "新一局首击前可以再换。这一步没有改动棋盘。",
                generated=True,
            )
        if target == current:
            return Turn(
                f"当前已经是「{difficulty_name(current)}」难度"
                f"（{mines_for(current)} 雷、{safe_total_for(current)} 个安全格），棋盘没有变化。"
                "首击前可以随时换一档。",
                generated=True,
            )
        best_times = _normalize_best_times(data.get("best_times"))
        fresh = self._blank_state(target, best_times)
        data.clear()
        data.update(fresh)
        return Turn(
            f"已切换到「{difficulty_name(target)}」难度：9×9 雷区里有 {mines_for(target)} 颗雷、"
            f"{safe_total_for(target)} 个安全格。还没有开始计时，首击一定安全，点任意一格开始吧。",
            "playful", generated=True,
        )

    def _reveal(self, data, index, rng):
        revealed = data["revealed"]
        flagged = data["flagged"]
        difficulty = self._difficulty(data)
        mines = mines_for(difficulty)
        safe_total = CELL_COUNT - mines
        if flagged[index]:
            return Turn(
                f"{position(index)}插着小旗，先把小旗取下来才能翻开。这一步没有生效。",
                generated=True,
            )
        if revealed[index]:
            return Turn(
                f"{position(index)}已经翻开了，不用再翻；数字格可以再点一次执行和值展开。这一步没有改动棋盘。",
                generated=True,
            )

        first = not data.get("placed")
        if first:
            self._place_mines(data, rng, index)
            data["started_at"] = float(self._clock())
            data["status"] = "playing"

        mine_cells = data["mine_cells"]
        mine_set = set(mine_cells)
        counts = self._mine_counts(mine_cells)
        data["hint"] = None
        data["moves"] = int(data.get("moves", 0)) + 1

        if index in mine_set:
            # The safe zone makes this unreachable with a faithful rng, but a
            # hostile rng must still not turn the opening click into a win.
            return self._lose(data, index, "reveal", [])

        opened = self._flood_open(data, index, counts)
        if self._revealed_count(data) >= safe_total:
            return self._win(data, index, opened, "reveal", first=first)

        seq = self._next_seq(data)
        event = {"seq": seq, "type": "reveal", "index": index, "indices": opened}
        if first:
            event["first"] = True
        data["last_event"] = event
        revealed_count = self._revealed_count(data)
        flags_used = self._flags_used(data)
        if first:
            return Turn(
                f"首击安全，雷区已在服务端布好：翻开{position(index)}，这一下展开 {len(opened)} 格。"
                f"已排查 {revealed_count}/{safe_total} 个安全格，剩余雷数 {mines - flags_used}。",
                "curious", generated=True,
            )
        return Turn(
            f"翻开{position(index)}，展开 {len(opened)} 格。"
            f"已排查 {revealed_count}/{safe_total} 个安全格，剩余雷数 {mines - flags_used}。",
            "playful", generated=True,
        )

    def _flag(self, data, index):
        revealed = data["revealed"]
        flagged = data["flagged"]
        mines = mines_for(self._difficulty(data))
        if revealed[index]:
            return Turn(
                f"{position(index)}已经翻开了，不能插旗。这一步没有生效。",
                generated=True,
            )
        flags_used = self._flags_used(data)
        if flagged[index]:
            data["flagged"][index] = False
            data["hint"] = None
            data["moves"] = int(data.get("moves", 0)) + 1
            seq = self._next_seq(data)
            data["last_event"] = {"seq": seq, "type": "unflag", "index": index, "flagged": False}
            left = mines - (flags_used - 1)
            return Turn(
                f"取下{position(index)}的小旗。已插旗 {flags_used - 1}/{mines} 面，剩余雷数 {left}。",
                "playful", generated=True,
            )
        if flags_used >= mines:
            return Turn(
                f"小旗已经用完啦（{mines}/{mines} 面）。先核对已有小旗，取下一面才能再插。这一步没有生效。",
                generated=True,
            )
        data["flagged"][index] = True
        data["hint"] = None
        data["moves"] = int(data.get("moves", 0)) + 1
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "flag", "index": index, "flagged": True}
        left = mines - (flags_used + 1)
        return Turn(
            f"在{position(index)}插上一面小旗。已插旗 {flags_used + 1}/{mines} 面，剩余雷数 {left}。",
            "playful", generated=True,
        )

    def _chord(self, data, index):
        revealed = data["revealed"]
        flagged = data["flagged"]
        difficulty = self._difficulty(data)
        mines = mines_for(difficulty)
        safe_total = CELL_COUNT - mines
        if not revealed[index]:
            return Turn(
                f"{position(index)}还没有翻开，不能做和值展开；先把它翻开吧。这一步没有生效。",
                generated=True,
            )
        if not data.get("placed") or not isinstance(data.get("mine_cells"), list):
            return Turn("雷区还没布置好，先翻开第一格吧。这一步没有生效。", generated=True)
        mine_cells = data["mine_cells"]
        mine_set = set(mine_cells)
        counts = self._mine_counts(mine_cells)
        value = counts[index]
        neighbors = NEIGHBORS[index]
        flag_count = sum(1 for neighbor in neighbors if flagged[neighbor])
        if value <= 0:
            return Turn(
                f"{position(index)}是空格，周围没有雷，不需要和值展开。这一步没有生效。",
                generated=True,
            )
        if flag_count != value:
            return Turn(
                f"{position(index)}是数字 {value}，周围现在有 {flag_count} 面小旗；"
                "旗数等于数字时才能和值展开。这一步没有生效。",
                generated=True,
            )
        targets = [neighbor for neighbor in neighbors if not revealed[neighbor] and not flagged[neighbor]]
        if not targets:
            return Turn(
                f"{position(index)}周围已经没有可展开的格子了。这一步没有生效。",
                generated=True,
            )

        data["hint"] = None
        data["moves"] = int(data.get("moves", 0)) + 1
        opened = []
        for neighbor in targets:
            if revealed[neighbor] or flagged[neighbor]:
                continue
            if neighbor in mine_set:
                return self._lose(data, neighbor, "chord", opened, origin=index)
            opened.extend(self._flood_open(data, neighbor, counts))
        if self._revealed_count(data) >= safe_total:
            return self._win(data, index, opened, "chord")

        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "chord", "index": index, "indices": opened}
        revealed_count = self._revealed_count(data)
        flags_used = self._flags_used(data)
        return Turn(
            f"对{position(index)}的数字执行和值展开，翻开 {len(opened)} 格。"
            f"已排查 {revealed_count}/{safe_total} 个安全格，剩余雷数 {mines - flags_used}。",
            "playful", generated=True,
        )

    # -------------------------------------------------------------------- hint
    def hint(self, data):
        """Mark one definitely safe, covered cell without opening it."""
        status = data.get("status")
        if status in ("won", "lost"):
            return Turn("这一局已经结束啦，不需要提示了。想再玩点“再来一局”重新布雷。", generated=True)
        if status == "stopped":
            return Turn("这一局已经收起来了，点“再来一局”重新布雷后再要提示吧。", generated=True)
        if not data.get("placed") or not isinstance(data.get("mine_cells"), list):
            return Turn(
                "第一格一定是安全的。先翻开任意一格，雷区布好后再给你提示位置；这一步没有改动棋盘。",
                "playful", generated=True,
            )
        revealed = data["revealed"]
        flagged = data["flagged"]
        mine_set = set(data["mine_cells"])
        candidates = [index for index in range(CELL_COUNT)
                      if not revealed[index] and not flagged[index] and index not in mine_set]
        if not candidates:
            return Turn("现在没有可以提示的安全格了。", generated=True)
        # Prefer a cell touching what is already known so the hint moves the
        # deduction forward; fall back to any safe covered cell.
        frontier = [index for index in candidates
                    if any(revealed[neighbor] for neighbor in NEIGHBORS[index])]
        pool = frontier or candidates
        hint_count = int(data.get("hint_count", 0))
        chosen = pool[hint_count % len(pool)]
        data["hint"] = chosen
        data["hint_count"] = hint_count + 1
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "hint", "index": chosen}
        return Turn(
            f"提示：{position(chosen)}一定安全，可以放心翻开。这里只标出位置，不自动翻牌，"
            "棋盘没有变化，这一步也不计步数。",
            "curious", generated=True,
        )

    # ---------------------------------------------------------------- endings
    def _win(self, data, origin, opened, cause, first=False):
        data["status"] = "won"
        data["ended_at"] = float(self._clock())
        data["exploded"] = None
        difficulty = self._difficulty(data)
        mines = mines_for(difficulty)
        safe_total = CELL_COUNT - mines
        for index in data["mine_cells"]:
            data["flagged"][index] = True
        elapsed = self._elapsed(data)
        moves = int(data.get("moves", 0))
        # Best times are whole seconds and must be positive.  A sub-second win
        # (only realistic for a first-click clear or a test clock) is recorded
        # as the one-second minimum so a first win always leaves a record.
        best_times = _normalize_best_times(data.get("best_times"))
        previous = best_times[difficulty]
        record = max(MIN_BEST_TIME, elapsed)
        new_best = previous is None or record < previous
        if new_best:
            best_times[difficulty] = record
        data["best_times"] = best_times
        data["new_best"] = new_best
        seq = self._next_seq(data)
        event = {"seq": seq, "type": "win", "index": origin, "indices": list(opened),
                 "cause": cause, "new_best": new_best}
        if first:
            event["first"] = True
        data["last_event"] = event
        name = difficulty_name(difficulty)
        best = best_times[difficulty]
        if new_best:
            record_line = f"刷新「{name}」最佳用时：{best} 秒！"
        else:
            record_line = f"「{name}」最佳用时仍是 {best} 秒，本局没有刷新纪录，再快一点就能超过它。"
        return Turn(
            f"清场成功！{safe_total} 个安全格全部排查完，用时 {elapsed} 秒、操作 {moves} 次，"
            f"{mines} 颗雷都已标出。{record_line}这局扫雷完成，点“再来一局”可以重新布雷。",
            "impressed", True, "puzzle_win", generated=True,
        )

    def _lose(self, data, exploded, cause, opened=(), origin=None):
        data["status"] = "lost"
        data["ended_at"] = float(self._clock())
        data["exploded"] = exploded
        data["new_best"] = False
        difficulty = self._difficulty(data)
        mines = mines_for(difficulty)
        safe_total = CELL_COUNT - mines
        seq = self._next_seq(data)
        event = {"seq": seq, "type": "hit_mine", "index": exploded,
                 "indices": list(opened), "cause": cause}
        if origin is not None:
            event["from"] = origin
        data["last_event"] = event
        elapsed = self._elapsed(data)
        revealed_count = self._revealed_count(data)
        moves = int(data.get("moves", 0))
        if cause == "chord":
            lead = f"和值展开时踩到雷了——{position(exploded)}藏着雷"
        else:
            lead = f"踩到雷了——{position(exploded)}藏着一颗雷"
        return Turn(
            f"{lead}。本局已排查 {revealed_count}/{safe_total} 个安全格，用时 {elapsed} 秒、"
            f"操作 {moves} 次。点“再来一局”换片雷区再来过。",
            "relaxed", True, "puzzle_over", generated=True,
        )

    def concede(self, data):
        status = data.get("status")
        if status == "stopped":
            return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)
        if status in ("won", "lost"):
            # Never rewrite an already recorded win or loss.
            text = ("这局扫雷已经清场成功啦，点“再来一局”可以重新布雷。"
                    if status == "won" else
                    "这局扫雷已经踩雷结束了，点“再来一局”可以重新布雷。")
            return Turn(text, "relaxed", True, self._outcome(data), generated=True)
        data["hint"] = None
        data["status"] = "stopped"
        if data.get("started_at") is not None:
            data["ended_at"] = float(self._clock())
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "stopped"}
        return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)

    def _stopped_facts(self, data):
        revealed_count = self._revealed_count(data)
        flags_used = self._flags_used(data)
        elapsed = self._elapsed(data)
        difficulty = self._difficulty(data)
        mines = mines_for(difficulty)
        safe_total = CELL_COUNT - mines
        if data.get("started_at") is None:
            return (f"这一局扫雷先收在这里：还没有翻开第一格，已插旗 {flags_used}/{mines} 面。"
                    "想继续时点“再来一局”，下一局会重新布雷。")
        return (f"这一局扫雷先收在这里：已排查 {revealed_count}/{safe_total} 个安全格，"
                f"已插旗 {flags_used}/{mines} 面，用时 {elapsed} 秒。"
                "想继续时点“再来一局”，下一局会重新布雷。")

    # ------------------------------------------------------------- text/copy
    def opening(self, data):
        difficulty = resolve_difficulty(data.get("difficulty")) if isinstance(data, dict) else DEFAULT_DIFFICULTY
        mines = mines_for(difficulty)
        safe_total = CELL_COUNT - mines
        return Turn(
            f"扫雷开始啦：9×9 的雷区，当前是「{difficulty_name(difficulty)}」难度——藏着 {mines} 颗雷、"
            f"{safe_total} 个安全格。首击前可以在棋盘左侧或上方切换难度：轻松 8 雷、标准 10 雷、挑战 13 雷。"
            "第一下点哪里都安全——雷会在首击之后才布下，而且首击格连同周围一圈都不会有雷。"
            "翻到数字就按数字推理，右键、长按或在“插旗模式”里插小旗；数字格再点一次可以按周围旗数和值展开。"
            f"把 {safe_total} 个安全格全部翻开就清场成功；每个难度都会记住最佳用时，先点一格开始吧。",
            "playful", generated=True,
        )

    def instructions(self, data):
        difficulty = resolve_difficulty(data.get("difficulty")) if isinstance(data, dict) else DEFAULT_DIFFICULTY
        mines = mines_for(difficulty)
        safe_total = CELL_COUNT - mines
        return (
            "扫雷是单人益智推理游戏：9×9 共 81 格，三档难度都保持 9×9——轻松 8 雷（73 个安全格）、"
            "标准 10 雷（71 个安全格，默认）、挑战 13 雷（68 个安全格）。"
            f"当前难度为「{difficulty_name(difficulty)}」，{mines} 颗雷、{safe_total} 个安全格。"
            "开局不会布雷，也不消耗随机数；第一次成功翻开后才用服务端随机数布雷，"
            "并保证首击格及其周围 3×3 邻域（越界裁剪）没有雷，所以首击一定是 0 格并自动级联展开；"
            "三档雷数（最多 13）都小于首击安全区之外最少的可用格数（72）。"
            "翻开 0 格会级联展开相邻格，已插旗的格子不会被自动翻开；翻开的数字格显示周围雷数。"
            "点击已翻开的数字格可执行“和值展开”：当周围旗数恰好等于该数字时，翻开所有未插旗的邻格；"
            "如果其中有未插旗的雷就立即踩雷判负，误插小旗导致和值展开踩雷也按同一规则处理。"
            "网页通过 api.move 提交 JSON：{\"action\":\"reveal\",\"index\":40} 翻开，"
            "{\"action\":\"flag\",\"index\":40} 插旗或取旗，{\"action\":\"chord\",\"index\":40} 对已翻开的数字格做和值展开；"
            "{\"action\":\"level\",\"value\":\"easy\"}、{\"action\":\"level\",\"value\":\"standard\"} 或 "
            "{\"action\":\"level\",\"value\":\"expert\"} 在首击前切换难度；"
            "index 是 0–80 的行优先编号，也可用 \"type\" 或 \"op\" 代替 \"action\"。"
            "切换难度只在 ready 阶段（还没成功翻开第一格）允许：不计步、不开始计时、不布雷、不消耗随机数，"
            "会清空当前未开始的插旗与提示并重置该难度棋盘，各难度已记录的最佳用时保留；"
            "第一次成功翻开后难度锁定，后续 level 操作会被拒绝并只返回说明，不改任何状态。"
            "每格未翻开时不能和值展开；已翻开的格子不能插旗；插旗不能翻牌；小旗上限等于当前难度的实际雷数（8/10/13 面）；"
            "对已翻开格再次发 reveal 是幂等的无操作。所有越界、类型错误、未知动作、额外字段和坏 JSON"
            "都不会改变任何状态，也不会消耗随机数。"
            "最佳用时：data.best_times 为每个难度单独记录已完成胜利的用时秒数（整数秒，无成绩为 None）；"
            "用时以服务端时钟计算（首击开始，胜利/踩雷/结束冻结），只有清场胜利才可能刷新纪录，"
            "且只有严格快于旧纪录（或首次）才更新并标记 new_best（公开字段 new_best 与 last_event.new_best）；"
            "踩雷、主动结束或中途重开都不记成绩；胜利用时不足 1 秒时按最小 1 秒记录。"
            "“再来一局”只从 previous_view 读取两项安全字段：合法难度（easy / standard / expert）"
            "和合法（非 bool、正整数、1–86400 秒）的 best_times；合法难度会沿用为上一局难度，"
            "缺失、旧版或非法的难度回退 standard，各档最佳用时继续保留；"
            "棋盘、雷位、难度名称、成绩展示等其它字段一律不信任。"
            "新一局首击前仍可切换难度，首击后锁定。"
            "提示：在“更多”里点“提示”，会指出一个确定安全、未翻开且未插旗的格子；"
            "提示只标位置、不自动翻开、不改变棋盘、不计步，下一次合法操作会清除提示；未布雷前不提供提示。"
            "把当前难度的全部安全格翻开即清场成功（outcome 为 puzzle_win）；踩雷则本局结束（outcome 为 puzzle_over）；"
            "在“更多”中主动结束本局 outcome 为 stopped。只有踩雷或清场后，公开视图才会给出 all_mines "
            "和逐格 mine 供终局展示；主动结束不会揭开雷区。"
            "公开字段：rows、cols、difficulty、difficulty_name、difficulties（每档 id/name/mines/safe_total/best_time）、"
            "mines、safe_total、flags_left、flags_used、revealed_count、moves、elapsed、started、started_at、hint、"
            "status、ended、finished、outcome、exploded、best_time、best_times、new_best、grid、last_event，"
            "终局（踩雷或清场）追加 all_mines。"
        )

    def describe_action(self, data, text):
        level = parse_level(text)
        if level is not None:
            name = difficulty_name(level)
            here = mines_for(level)
            if isinstance(data, dict) and (
                data.get("placed") is True
                or data.get("started_at") is not None
                or data.get("status") not in (None, "ready")
            ):
                return "尝试在难度锁定后切换难度（没有生效）"
            if isinstance(data, dict) and self._difficulty(data) == level:
                return f"确认继续使用「{name}」难度（{here} 雷）"
            return f"切换到「{name}」难度（{here} 雷）"
        parsed = parse_move(text)
        if parsed is None:
            return "尝试执行无效的扫雷操作（已忽略）"
        action, index = parsed
        here = position(index)
        revealed, flagged = self._known_cells(data)
        if action == "reveal":
            if revealed is not None and revealed[index]:
                return f"点了已经翻开的{here}"
            if flagged is not None and flagged[index]:
                return f"点了插着小旗的{here}（没有生效）"
            return f"翻开{here}"
        if action == "flag":
            if revealed is not None and revealed[index]:
                return f"尝试在已翻开的{here}插旗（没有生效）"
            if flagged is not None and flagged[index]:
                return f"取下{here}的小旗"
            return f"在{here}插上一面小旗"
        return f"对{here}的数字执行和值展开"

    def scene_details(self, view):
        if not isinstance(view, dict):
            return None
        difficulty = resolve_difficulty(view.get("difficulty"))
        default_mines = mines_for(difficulty)
        mines = self._view_int(view, "mines", default_mines)
        if mines <= 0:
            mines = default_mines
        if mines >= CELL_COUNT:
            mines = default_mines
        default_safe = CELL_COUNT - mines
        safe_total = self._view_int(view, "safe_total", default_safe)
        if safe_total <= 0:
            safe_total = default_safe
        revealed = max(0, min(safe_total, self._view_int(view, "revealed_count", 0)))
        flags_left = self._view_int(view, "flags_left", max(0, mines - self._view_int(view, "flags_used", 0)))
        flags_used = self._view_int(view, "flags_used", max(0, mines - flags_left))
        flags_left = max(0, min(mines, flags_left))
        flags_used = max(0, min(mines, flags_used))
        moves = self._view_int(view, "moves", 0)
        elapsed = self._view_int(view, "elapsed", 0)
        status = view.get("status") if view.get("status") in STATUSES else "unknown"
        outcome = view.get("outcome") if isinstance(view.get("outcome"), str) else ""
        event = view.get("last_event") if isinstance(view.get("last_event"), dict) else {}
        last_action = self._event_summary(event)
        hint = view.get("hint")
        hint_text = f"{position(hint)}是安全的" if _is_index(hint) else ""
        best_times = _normalize_best_times(view.get("best_times"))
        best_time = _normalize_best_times({difficulty: view.get("best_time")})[difficulty]
        if best_time is None:
            best_time = best_times[difficulty]
        new_best = status == "won" and view.get("new_best") is True and best_time is not None

        head = f"扫雷（9×9，「{difficulty_name(difficulty)}」{mines} 雷）"
        if status == "won":
            summary = (f"{head}：清场成功，{revealed}/{safe_total} 个安全格全部排查，"
                       f"已插旗 {flags_used}/{mines} 面，用时 {elapsed} 秒、操作 {moves} 次。")
            if new_best:
                summary += f"刷新「{difficulty_name(difficulty)}」最佳用时：{best_time} 秒。"
            elif best_time is not None:
                summary += f"「{difficulty_name(difficulty)}」最佳用时 {best_time} 秒未刷新。"
        elif status == "lost":
            summary = (f"{head}：踩雷结束，已排查 {revealed}/{safe_total} 个安全格，"
                       f"已插旗 {flags_used}/{mines} 面，用时 {elapsed} 秒、操作 {moves} 次。")
        elif status == "stopped":
            summary = (f"{head}：已主动结束本局，已排查 {revealed}/{safe_total} 个安全格，"
                       f"已插旗 {flags_used}/{mines} 面，用时 {elapsed} 秒。")
        elif status == "ready":
            summary = (f"{head}：尚未翻开第一格，已插旗 {flags_used}/{mines} 面，"
                       f"用时 {elapsed} 秒。")
        else:
            summary = (f"{head}：已排查 {revealed}/{safe_total} 个安全格，"
                       f"已插旗 {flags_used}/{mines} 面，剩余雷数 {flags_left}，"
                       f"已操作 {moves} 次、用时 {elapsed} 秒。")
        if status in ("ready", "playing") and last_action:
            summary += f"最近动作：{last_action}。"
        if hint_text and status in ("ready", "playing"):
            summary += f"提示：{hint_text}。"
        return {
            "summary": summary,
            "progress": f"{revealed}/{safe_total}",
            "revealed_count": revealed,
            "safe_total": safe_total,
            "mines": mines,
            "flags_used": flags_used,
            "flags_left": flags_left,
            "moves": moves,
            "elapsed": elapsed,
            "difficulty": difficulty,
            "difficulty_name": difficulty_name(difficulty),
            "best_time": best_time,
            "new_best": new_best,
            "status": status,
            "outcome": outcome,
            "last_action": last_action,
            "hint": hint_text,
        }

    @staticmethod
    def _event_summary(event):
        kind = event.get("type") if isinstance(event, dict) else ""
        index = event.get("index") if isinstance(event, dict) and _is_index(event.get("index")) else None
        indices = event.get("indices") if isinstance(event, dict) else None
        if not isinstance(indices, list):
            indices = []
        if kind == "start":
            return "尚未开始"
        if kind == "reveal" and index is not None:
            prefix = "首击" if event.get("first") is True else ""
            return f"{prefix}翻开{position(index)}，展开 {len(indices)} 格"
        if kind == "flag" and index is not None:
            return f"在{position(index)}插上一面小旗"
        if kind == "unflag" and index is not None:
            return f"取下{position(index)}的小旗"
        if kind == "chord" and index is not None:
            return f"对{position(index)}执行和值展开，翻开 {len(indices)} 格"
        if kind == "hint" and index is not None:
            return f"提示{position(index)}是安全的"
        if kind == "win":
            return "排完全部安全格，清场成功" + (f"（最后一手在{position(index)}）" if index is not None else "")
        if kind == "hit_mine" and index is not None:
            prefix = "和值展开时" if event.get("cause") == "chord" else ""
            return f"{prefix}踩到{position(index)}的雷"
        if kind == "stopped":
            return "主动结束了本局"
        return ""

    # ----------------------------------------------------------------- helpers
    def _difficulty(self, data):
        """Resolve the stored difficulty; legacy states without it are standard.

        A state whose ``mines`` disagree with its stored difficulty is not a
        faithful state, so the public/read helpers fall back to standard rather
        than crash; :meth:`_data_ok` rejects such a state for moves.
        """
        difficulty = resolve_difficulty(data.get("difficulty") if isinstance(data, dict) else None)
        if isinstance(data, dict) and data.get("mines") != mines_for(difficulty):
            return DEFAULT_DIFFICULTY
        return difficulty

    def _next_seq(self, data):
        data["event_seq"] = int(data.get("event_seq", 0)) + 1
        return data["event_seq"]

    def _place_mines(self, data, rng, first_index):
        mines = mines_for(self._difficulty(data))
        forbidden = SAFE_ZONES[first_index]
        candidates = [index for index in range(CELL_COUNT) if index not in forbidden]
        if not 1 <= mines <= len(candidates):
            raise ValueError("mine count does not fit outside the first-click safe zone")
        mine_cells = sorted(rng.sample(candidates, mines))
        data["mine_cells"] = mine_cells
        data["placed"] = True

    @staticmethod
    def _mine_counts(mine_cells):
        mine_set = set(mine_cells)
        return [sum(1 for neighbor in NEIGHBORS[index] if neighbor in mine_set)
                for index in range(CELL_COUNT)]

    @staticmethod
    def _flood_open(data, start, counts):
        """Open *start* (known safe) and cascade through zero cells."""
        revealed = data["revealed"]
        flagged = data["flagged"]
        opened = []
        stack = [start]
        while stack:
            current = stack.pop()
            if revealed[current] or flagged[current]:
                continue
            revealed[current] = True
            opened.append(current)
            if counts[current] == 0:
                for neighbor in reversed(NEIGHBORS[current]):
                    if not revealed[neighbor] and not flagged[neighbor]:
                        stack.append(neighbor)
        return opened

    @staticmethod
    def _revealed_count(data):
        return sum(1 for value in data["revealed"] if value)

    @staticmethod
    def _flags_used(data):
        return sum(1 for value in data["flagged"] if value)

    @staticmethod
    def _outcome(data):
        return {"won": "puzzle_win", "lost": "puzzle_over", "stopped": "stopped"}.get(data.get("status"), "")

    def _elapsed(self, data):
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
        elif data.get("status") in ("won", "lost", "stopped"):
            cutoff = started_at
        else:
            cutoff = self._clock()
        try:
            return max(0, int(float(cutoff) - float(started_at)))
        except (TypeError, ValueError, OverflowError):
            return 0

    def _data_ok(self, data):
        if not isinstance(data, dict):
            return False
        if data.get("rows") != ROWS or data.get("cols") != COLS:
            return False
        raw_difficulty = data.get("difficulty")
        if raw_difficulty is not None and (
            not isinstance(raw_difficulty, str) or raw_difficulty not in DIFFICULTIES
        ):
            return False
        difficulty = resolve_difficulty(raw_difficulty)
        mines = mines_for(difficulty)
        if data.get("mines") != mines:
            return False
        if data.get("status") not in STATUSES:
            return False
        for key in ("revealed", "flagged"):
            value = data.get(key)
            if (not isinstance(value, list) or len(value) != CELL_COUNT
                    or any(type(item) is not bool for item in value)):
                return False
        if type(data.get("event_seq")) is not int or type(data.get("moves")) is not int:
            return False
        mine_cells = data.get("mine_cells")
        placed = data.get("placed") is True
        if placed:
            if (not isinstance(mine_cells, list) or len(mine_cells) != mines
                    or any(not _is_index(value) for value in mine_cells)
                    or len(set(mine_cells)) != mines):
                return False
        elif mine_cells is not None:
            return False
        return True

    @staticmethod
    def _known_cells(data):
        if not isinstance(data, dict):
            return None, None
        revealed = data.get("revealed")
        flagged = data.get("flagged")
        if (not isinstance(revealed, list) or len(revealed) != CELL_COUNT
                or not isinstance(flagged, list) or len(flagged) != CELL_COUNT):
            return None, None
        return revealed, flagged

    @staticmethod
    def _view_int(view, key, default):
        value = view.get(key)
        if type(value) is int:
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return default
