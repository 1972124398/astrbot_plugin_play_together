"""海战棋 (Battleship) — 8×8 fleet duel against a hunting AI, co-op friendly.

Rules
-----
Both sides hide a fleet of five ships with lengths ``(4, 3, 3, 2, 2)``
(14 cells) on an 8×8 chart.  Ships are straight, may touch each other and may
not overlap.  The human fires first (``next == "human"``).  A hit keeps the
turn, a miss hands the turn to the companion AI.  The first side whose whole
fleet is sunk loses.  ``concede`` is a forfeit (``bot_won``); ``stop`` simply
puts the round away (``stopped``).  Party tables (2–4 friends) all share the
human side: the room shell only lets them act while ``next == "human"`` and
schedules the AI turn whenever ``next == "ai"``, so nothing extra is needed
from the rules.

Public view encoding (``public`` / ``public(viewer=...)``)
----------------------------------------------------------
``my_board``   0 = untouched water, 1 = own ship (not hit yet),
               2 = own ship hit, 3 = own water hit by the AI (miss).
``enemy_board``0 = unknown, 1 = missed, 2 = hit (ship still afloat),
               3 = sunk ship cell (only cells that were all hit).
Rows are 0–7 top→bottom, columns 0–7 left→right; the UI shows columns A–H
and rows 1–8 (``coord`` = ``FILES[col] + str(row + 1)``).

The hidden enemy fleet never crosses the projection: while a ship is afloat
its cells are absent from ``enemy_board``/``enemy_fleet``.  Only sunk ships
(finished business, every cell already hit) reveal their cells.  The view is
rebuilt from an explicit allowlist and deep-copied on every call; damaged or
hostile state falls back to a safe, already-stopped view instead of raising.

AI (no cheating)
----------------
``ai_turn`` only reads the AI's own shot log (``ai_log``) and the cells that
log already hit, plus the public ship lengths.  ``choose_shot`` is a pure
hunt/target function over ``(tried, unavailable, open_hits, remaining_lengths)``
that the hint action reuses on the public projection.  Target mode enumerates
every placement of the remaining ships that fits the known hits/misses and
shoots the untried cell with the highest placement count (ties prefer cells
adjacent to open hits).  Hunt mode does the same density count on a checkerboard
parity class, falling back to any remaining cell.  It never consults the hidden
enemy layout and never repeats or leaves the board.

Best record
-----------
``best_shots`` is the fewest human shots in a single solo victory (14–64).
``new_best_shots`` is true only on a win that strictly beats the stored record
(the first recorded win counts).  ``restart`` reads only a validated
``best_shots`` from ``previous_view``.  Party rooms are never persisted by
``state.record_bests`` (mode guard), though the view still carries whatever
best was known when the room started.
"""

import copy
import json
import random

from .game_api import CASUAL_GAMES, Game, Turn

BATTLESHIP_KEYS = ("battleship",)
GAME_KEY = "battleship"
GAME_NAME = "海战棋"

SIZE = 8
FILES = "ABCDEFGH"
TOTAL_SHIP_CELLS = 14
SHOTS_MIN = 14
SHOTS_MAX = 64

FLEET_SPECS = (
    {"id": 0, "name": "旗舰", "length": 4},
    {"id": 1, "name": "巡洋舰", "length": 3},
    {"id": 2, "name": "驱逐舰", "length": 3},
    {"id": 3, "name": "护卫舰", "length": 2},
    {"id": 4, "name": "潜艇", "length": 2},
)
FLEET_LENGTHS = tuple(spec["length"] for spec in FLEET_SPECS)  # (4, 3, 3, 2, 2)
FLEET_NAMES = tuple(spec["name"] for spec in FLEET_SPECS)
SHIPS_TOTAL = len(FLEET_SPECS)

# AI pacing (seconds).  A hit keeps the turn, so the follow-up shot may come a
# touch faster; both values stay inside the promised 0.4–0.55 s window.
AI_DELAY = 0.5
AI_DELAY_HIT = 0.4

STAGE_PLACING = "placing"
STAGE_BATTLE = "battle"
STAGES = (STAGE_PLACING, STAGE_BATTLE)

STATUS_PLACING = "placing"
STATUS_PLAYING = "playing"
STATUS_USER_WON = "user_won"
STATUS_BOT_WON = "bot_won"
STATUS_STOPPED = "stopped"
STATUSES = (STATUS_PLACING, STATUS_PLAYING, STATUS_USER_WON, STATUS_BOT_WON, STATUS_STOPPED)
TERMINAL_STATUSES = frozenset((STATUS_USER_WON, STATUS_BOT_WON, STATUS_STOPPED))

END_REASONS = frozenset(("", "fleet_destroyed", "fleet_lost", "conceded", "stopped", "abandoned"))
_END_REASON_BY_STATUS = {
    STATUS_USER_WON: "fleet_destroyed",
    STATUS_BOT_WON: "fleet_lost",
    STATUS_STOPPED: "abandoned",
}

ACTIONS = ("reroll", "start", "fire", "concede", "stop")

# public board cell codes shared with web/games/battleship.js
MY_UNKNOWN = 0
MY_SHIP = 1
MY_SHIP_HIT = 2
MY_MISS = 3
ENEMY_UNKNOWN = 0
ENEMY_MISS = 1
ENEMY_HIT = 2
ENEMY_SUNK = 3

PUBLIC_KEYS = frozenset((
    "game_name", "size",
    "stage", "status", "next", "turn", "finished", "outcome", "end_reason",
    "my_board", "enemy_board", "my_fleet", "enemy_fleet",
    "my_remaining_ships", "my_remaining_cells",
    "enemy_remaining_ships", "enemy_remaining_cells",
    "ships_total", "fleet_cells",
    "shots", "hits", "accuracy", "ai_shots", "ai_hits", "ai_accuracy",
    "streak", "ai_streak",
    "last_shot", "last_ai_shot", "last_event", "event_seq",
    "best_shots", "new_best_shots", "hint", "rules", "coordinates",
))
FLEET_PUBLIC_KEYS = frozenset(("id", "name", "length", "hits", "sunk", "remaining", "cells"))
SHOT_PUBLIC_KEYS = frozenset((
    "seq", "row", "col", "coord", "hit", "sunk",
    "ship", "ship_id", "ship_length", "ship_hits",
))
EVENT_PUBLIC_KEYS = frozenset((
    "seq", "type", "actor", "row", "col", "coord", "hit", "sunk",
    "ship", "ship_id", "outcome", "stage",
))

_BROKEN_TEXT = ("这局的海图数据好像损坏了，点“再来一局”重新布阵就能继续玩。"
                "这一步没有改动任何东西。")
_FINISHED_TEXT = "这一局已经结束了，想继续可以点“再来一局”重新布阵。"
_INVALID_ACTION_TEXT = ("没看懂这一步的操作。海战棋支持：重新布阵、开始作战、"
                        "在敌方海域选格开炮、认输。")


# --------------------------------------------------------------------------
# Small pure helpers
# --------------------------------------------------------------------------
def is_plain_int(value):
    """True only for real ``int`` values (bools, floats and strings rejected)."""
    return type(value) is int


def coord_text(row, col):
    """``(2, 3)`` → ``"D3"`` (column A–H, row 1–8)."""
    return f"{FILES[col]}{row + 1}"


def _in_bounds(row, col):
    return type(row) is int and type(col) is int and 0 <= row < SIZE and 0 <= col < SIZE


def _pick_index(rng, count):
    """Draw an index ``0 <= i < count`` from *rng*, tolerating odd stubs."""
    if count <= 1:
        return 0
    for name in ("randrange", "randint"):
        method = getattr(rng, name, None)
        if callable(method):
            try:
                value = method(count) if name == "randrange" else method(0, count - 1)
            except Exception:  # noqa: BLE001 - a hostile rng must not break a deal
                continue
            if is_plain_int(value) and 0 <= value < count:
                return value
    choice = getattr(rng, "choice", None)
    if callable(choice):
        try:
            value = choice(list(range(count)))
        except Exception:  # noqa: BLE001
            value = None
        if is_plain_int(value) and 0 <= value < count:
            return value
    return 0


def _placement_cells(length, rows=None, cols=None):
    """Yield every straight placement of *length* on the chart (generator)."""
    for row in range(SIZE):
        for col in range(SIZE):
            if col + length <= SIZE:
                yield tuple((row, col + step) for step in range(length))
            if length > 1 and row + length <= SIZE:
                yield tuple((row + step, col) for step in range(length))


def _fleet_cell_set(ships):
    return {(cell[0], cell[1]) for ship in ships for cell in ship["cells"]}


def _ship_cell_set(ship):
    return {(cell[0], cell[1]) for cell in ship["cells"]}


def _ship_at(ships, row, col):
    for ship in ships:
        if [row, col] in ship["cells"]:
            return ship
    return None


def _layout_key(ships):
    """Order-insensitive fingerprint of a fleet layout (for layout avoidance)."""
    return tuple(sorted(tuple((cell[0], cell[1]) for cell in ship["cells"]) for ship in ships))


def _fallback_ships():
    """A deterministic, always-valid layout used only if an rng misbehaves."""
    return [
        {"id": 0, "name": FLEET_NAMES[0], "length": 4, "cells": [[0, 0], [0, 1], [0, 2], [0, 3]]},
        {"id": 1, "name": FLEET_NAMES[1], "length": 3, "cells": [[2, 0], [2, 1], [2, 2]]},
        {"id": 2, "name": FLEET_NAMES[2], "length": 3, "cells": [[4, 0], [4, 1], [4, 2]]},
        {"id": 3, "name": FLEET_NAMES[3], "length": 2, "cells": [[6, 0], [6, 1]]},
        {"id": 4, "name": FLEET_NAMES[4], "length": 2, "cells": [[7, 5], [7, 6]]},
    ]


def _place_fleet(rng, shift=0):
    """Randomly place the whole fleet; always valid, never overlapping.

    ``shift`` only nudges the first ship's picked option, so consecutive calls
    can dodge the previous layout even with a constant/stub rng.
    """
    occupied = set()
    ships = []
    for index, spec in enumerate(FLEET_SPECS):
        length = spec["length"]
        options = []
        for cells in _placement_cells(length):
            if not any(cell in occupied for cell in cells):
                options.append(cells)
        if not options:
            return None
        pick = _pick_index(rng, len(options))
        if index == 0:
            pick = (pick + shift) % len(options)
        cells = options[pick]
        occupied.update(cells)
        ships.append({"id": spec["id"], "name": spec["name"], "length": length,
                      "cells": [[row, col] for row, col in cells]})
    return ships


def _place_avoiding(rng, avoid_key=None):
    """Place the human fleet, trying hard to differ from *avoid_key*."""
    last = None
    for attempt in range(24):
        ships = _place_fleet(rng, shift=attempt)
        if ships is None:
            continue
        last = ships
        if avoid_key is None or _layout_key(ships) != avoid_key:
            return ships
    return last if last is not None else _fallback_ships()


def _deal(rng, avoid_key=None):
    """Return ``(human_ships, enemy_ships)``; both are fresh, valid layouts."""
    enemy = None
    for _ in range(8):
        enemy = _place_fleet(rng)
        if enemy is not None:
            break
    if enemy is None:
        enemy = _fallback_ships()
    human = _place_avoiding(rng, avoid_key)
    return human, enemy


# --------------------------------------------------------------------------
# AI target selection (pure; also reused by ``hint`` on the public view)
# --------------------------------------------------------------------------
def _validated_cells(values):
    cells = set()
    for item in values or ():
        if isinstance(item, (tuple, list)) and len(item) == 2:
            row, col = item[0], item[1]
            if _in_bounds(row, col):
                cells.add((row, col))
    return cells


def _valid_lengths(values):
    lengths = []
    for value in values or ():
        if is_plain_int(value) and 1 <= value <= SIZE:
            lengths.append(value)
    return sorted(set(lengths))


def choose_shot(tried, unavailable, open_hits, remaining_lengths):
    """Pick the next untried cell from *public* knowledge only.

    ``tried`` are all cells already fired at; ``unavailable`` are cells that
    cannot hold a still-unsunk ship (misses and sunk ships); ``open_hits`` are
    hit cells of ships not yet sunk; ``remaining_lengths`` are the lengths of
    the ships still afloat.  Returns ``(row, col)`` or ``None``.

    Target mode: count every placement of a remaining ship that avoids
    ``unavailable``, includes at least one open hit, and only covers untried
    cells besides hits.  Shoot the untried cell covered by the most such
    placements.  Hunt mode: count placements that avoid all tried/unavailable
    cells, preferring the even checkerboard parity, then any remaining cell.
    The function is deterministic and never reads a fleet layout.
    """
    tried = _validated_cells(tried)
    unavailable = _validated_cells(unavailable)
    targets = _validated_cells(open_hits) & (tried - unavailable)
    lengths = _valid_lengths(remaining_lengths)

    # ---- target mode: finish what is already hit -------------------------
    if targets:
        counts = {}
        for length in lengths:
            for cells in _placement_cells(length):
                if any(cell in unavailable for cell in cells):
                    continue
                if not any(cell in targets for cell in cells):
                    continue
                for cell in cells:
                    if cell not in tried:
                        counts[cell] = counts.get(cell, 0) + 1
        if counts:
            def near(cell):
                row, col = cell
                return sum(1 for nb in ((row - 1, col), (row + 1, col), (row, col - 1), (row, col + 1))
                           if nb in targets)
            return min(counts, key=lambda cell: (-counts[cell], -near(cell), cell[0], cell[1]))
        neighbours = set()
        for row, col in targets:
            for nb in ((row - 1, col), (row + 1, col), (row, col - 1), (row, col + 1)):
                if _in_bounds(nb[0], nb[1]) and nb not in tried and nb not in unavailable:
                    neighbours.add(nb)
        if neighbours:
            return min(neighbours)
        # inconsistent knowledge (an open hit can no longer be covered):
        # fall through to the hunt so the AI still fires a legal shot.

    # ---- hunt mode: density over the checkerboard parity ------------------
    remaining = [(row, col) for row in range(SIZE) for col in range(SIZE)
                 if (row, col) not in tried and (row, col) not in unavailable]
    if not remaining:
        return None

    def collect(parity):
        counts = {}
        for length in lengths:
            for cells in _placement_cells(length):
                if any(cell in tried or cell in unavailable for cell in cells):
                    continue
                for cell in cells:
                    if parity is None or (cell[0] + cell[1]) % 2 == parity:
                        counts[cell] = counts.get(cell, 0) + 1
        return counts

    for parity in (0, 1, None):
        counts = collect(parity)
        if counts:
            return min(counts, key=lambda cell: (-counts[cell], cell[0], cell[1]))
    # No remaining ship fits anywhere according to the knowledge (only possible
    # on an inconsistent board): still fire at a legal, untried cell.
    return min(remaining)


# --------------------------------------------------------------------------
# Defensive parsing helpers
# --------------------------------------------------------------------------
def _normalize_cells(raw, length):
    """Validate/normalize one ship's cells; return sorted tuples or ``None``."""
    if not isinstance(raw, (list, tuple)) or len(raw) != length:
        return None
    cells = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return None
        row, col = item[0], item[1]
        if not _in_bounds(row, col):
            return None
        cells.append((row, col))
    cells = sorted(cells)
    if len(set(cells)) != length:
        return None
    rows = {cell[0] for cell in cells}
    cols = {cell[1] for cell in cells}
    if len(rows) == 1:
        start = cells[0][1]
        return cells if [cell[1] for cell in cells] == list(range(start, start + length)) else None
    if len(cols) == 1:
        start = cells[0][0]
        return cells if [cell[0] for cell in cells] == list(range(start, start + length)) else None
    return None


def _fleet_from_data(raw):
    """Rebuild the canonical 5-ship fleet from *raw*, or ``None`` if invalid."""
    if not isinstance(raw, (list, tuple)) or len(raw) != SHIPS_TOTAL:
        return None
    ships = []
    occupied = set()
    for index, spec in enumerate(FLEET_SPECS):
        item = raw[index]
        if not isinstance(item, dict):
            return None
        if "id" in item and item.get("id") != spec["id"]:
            return None
        if "length" in item and item.get("length") != spec["length"]:
            return None
        cells = _normalize_cells(item.get("cells"), spec["length"])
        if cells is None:
            return None
        if occupied & set(cells):
            return None
        occupied.update(cells)
        ships.append({"id": spec["id"], "name": spec["name"], "length": spec["length"],
                      "cells": [[row, col] for row, col in cells]})
    return ships


def _log_from_data(raw):
    """Rebuild a shot log as a list of ``{"row", "col"}`` dicts, or ``None``."""
    if not isinstance(raw, (list, tuple)) or len(raw) > SHOTS_MAX:
        return None
    log = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            return None
        row, col = item.get("row"), item.get("col")
        if not _in_bounds(row, col) or (row, col) in seen:
            return None
        seen.add((row, col))
        log.append({"row": row, "col": col})
    return log


def _valid_best(value):
    """A sane fewest-shots record: real int in 14..64, otherwise ``None``."""
    if is_plain_int(value) and SHOTS_MIN <= value <= SHOTS_MAX:
        return value
    return None


def parse_action(value):
    """Parse an ``advance`` payload (JSON text or already-decoded dict)."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            payload = json.loads(value)
        except (ValueError, TypeError):
            return None
        return payload if isinstance(payload, dict) else None
    return None


def _state_ok(data):
    """Cheap structural validation; never raises and never mutates."""
    try:
        if not isinstance(data, dict):
            return False
        stage = data.get("stage")
        status = data.get("status")
        if stage not in STAGES or status not in STATUSES:
            return False
        if status == STATUS_PLACING and stage != STAGE_PLACING:
            return False
        if status == STATUS_PLAYING and stage != STAGE_BATTLE:
            return False
        if "outcome" in data and data.get("outcome") not in ("", None, STATUS_USER_WON,
                                                             STATUS_BOT_WON, STATUS_STOPPED):
            return False
        best = data.get("best_shots")
        if best is not None and _valid_best(best) is None:
            return False
        if not isinstance(data.get("new_best_shots"), bool):
            return False
        seq = data.get("event_seq")
        if not is_plain_int(seq) or seq < 0:
            return False
        if not isinstance(data.get("last_event"), dict):
            return False
        my_ships = _fleet_from_data(data.get("my_ships"))
        enemy_ships = _fleet_from_data(data.get("enemy_ships"))
        if my_ships is None or enemy_ships is None:
            return False
        player_log = _log_from_data(data.get("player_log"))
        ai_log = _log_from_data(data.get("ai_log"))
        if player_log is None or ai_log is None:
            return False
        # A player shot and an AI shot never target the same board, so the two
        # logs are independent; each is unique within itself (checked above).
        if data.get("next") not in ("human", "ai", "finished"):
            return False
        return True
    except Exception:  # noqa: BLE001 - validation must never escape
        return False


def _previous_best(previous_view):
    if isinstance(previous_view, dict):
        return _valid_best(previous_view.get("best_shots"))
    return None


def _previous_layout(previous_view):
    """Fingerprint of the previously shown own fleet (already public info)."""
    if not isinstance(previous_view, dict):
        return None
    fleet = previous_view.get("my_fleet")
    if not isinstance(fleet, (list, tuple)) or len(fleet) != SHIPS_TOTAL:
        return None
    key = []
    for index, spec in enumerate(FLEET_SPECS):
        item = fleet[index]
        if not isinstance(item, dict):
            return None
        if item.get("length") not in (None, spec["length"]):
            return None
        cells = _normalize_cells(item.get("cells"), spec["length"])
        if cells is None:
            return None
        key.append(tuple(cells))
    # The re-ordered cells must not overlap either.
    flat = [cell for ship in key for cell in ship]
    if len(set(flat)) != TOTAL_SHIP_CELLS:
        return None
    return tuple(sorted(key))


def _fresh_state(rng, best_shots=None, avoid_key=None):
    """Build a brand-new placing state with two freshly dealt fleets."""
    my_ships, enemy_ships = _deal(rng, avoid_key)
    return {
        "v": 1,
        "stage": STAGE_PLACING,
        "status": STATUS_PLACING,
        "outcome": "",
        "next": "human",
        "end_reason": "",
        "my_ships": my_ships,
        "enemy_ships": enemy_ships,
        "player_log": [],
        "ai_log": [],
        "event_seq": 0,
        "last_event": {"seq": 0, "type": "new_game", "actor": "system", "stage": STAGE_PLACING},
        "best_shots": _valid_best(best_shots),
        "new_best_shots": False,
    }


def _next_seq(data):
    previous = data.get("event_seq")
    seq = previous + 1 if is_plain_int(previous) and previous >= 0 else 1
    data["event_seq"] = seq
    return seq


def _trailing_hits(log, ship_cells):
    streak = 0
    for item in reversed(log):
        if (item["row"], item["col"]) in ship_cells:
            streak += 1
        else:
            break
    return streak


# --------------------------------------------------------------------------
# The game
# --------------------------------------------------------------------------
class BattleshipGame(Game):
    """海战棋：8×8、5 艘战舰、人类先手，猎杀 AI + 2–4 人同乐共用一方。"""

    name = GAME_NAME
    short_name = GAME_NAME
    aliases = {
        "battleship", "battleships", "battleship game", "sea battle", "naval battle",
        "海战棋", "海战", "战舰", "舰队", "舰队对决", "沉船", "海战游戏", "战列舰",
    }
    # Card copy only (<= 28 characters); the full rules live in opening/instructions.
    description = "布好五艘战舰，点坐标开炮，先击沉对方整支舰队。"
    icon = "舰"
    category = CASUAL_GAMES
    duration = "5–10 分钟"
    web_script = "games/battleship.js"
    player_roles = {
        "human": "用户玩家（或好友队），负责布阵、在敌方海域开炮、要提示和认输",
        "ai": "你，AI伙伴，指挥敌方舰队按猎杀策略自动开炮，也陪玩家聊战局和海运氛围",
    }
    quick_messages = (
        ("给我支个招", "看看现在这盘海战棋的公开局面，帮我分析下一炮打哪里比较好，讲讲理由；别透露任何没公开的敌舰位置。"),
        ("刚才那炮怎么样？", "你觉得我刚才那一炮怎么样？结合现在的战况夸夸或者调侃一下。"),
        ("现在谁占优？", "用几句话说说这盘海战棋现在的局势：双方还剩多少舰船和格子，谁更占优。"),
        ("来点海战气氛", "给这盘海战棋来一句有海图作战室氛围的鼓励，别太长。"),
    )

    # ------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        """Deal a fresh round in the placing stage (both fleets random)."""
        return _fresh_state(rng)

    def restart(self, config, rng, previous_view):
        """Fresh fleets + reset counters, keeping only a valid ``best_shots``.

        Reads nothing else from *previous_view* except the already-public own
        fleet layout, used purely to avoid dealing the exact same arrangement
        twice in a row.
        """
        return _fresh_state(rng, _previous_best(previous_view), _previous_layout(previous_view))

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "认输", "hint": True}

    # ------------------------------------------------------------------ copy
    def opening(self, data):
        intro = ("海战棋开始啦！8×8 海图上，你的 5 艘战舰已经随机布好：旗舰 4 格、巡洋舰 3 格、"
                 "驱逐舰 3 格、护卫舰 2 格、潜艇 2 格，共 14 格；横竖摆放、可以相邻、不能重叠。")
        coords = "坐标按列 A–H、行 1–8 显示，比如 C4 就是第 4 行、第 3 列（接口里 row=3、col=2）。"
        if not _state_ok(data):
            return Turn(intro + coords + "点“再来一局”重新布阵就能继续。", "playful", generated=True)
        status = data["status"]
        best = _valid_best(data.get("best_shots"))
        record = (f"你的最少炮击纪录是 {best} 炮，看看这次能不能破纪录。"
                  if best is not None else "还没有最少炮击纪录，第一场胜利就会写下一个。")
        if status == STATUS_PLACING:
            return Turn(
                intro + coords
                + "现在还在布阵阶段：可以点“重新布阵”换一套阵型，满意后点“开始作战”。"
                "开战后你先开炮；命中还能继续开炮，未命中就轮到伙伴。"
                "谁先把对方 5 艘战舰全部击沉谁获胜。" + record,
                "playful", generated=True,
            )
        if status in TERMINAL_STATUSES:
            if data.get("end_reason") == "abandoned":
                lead = "这局海战棋已经放下了（不算胜负）。"
            else:
                lead = "这局海战棋已经结束啦。"
            return Turn(lead + self._result_line(data) + "点“再来一局”会重新布阵，保留最少炮击纪录。",
                        "relaxed", True, status, generated=True)
        return Turn(
            "海战棋作战中！" + coords + "在“敌方海域”点没探测过的格子开炮；"
            "命中后仍由你继续开炮，未命中则轮到伙伴。点“提示”可以得到一炮建议。" + record,
            "playful", generated=True,
        )

    def instructions(self, data):
        rules = (
            "海战棋（Battleship）：8×8 海图，双方各有 5 艘战舰，长度分别为旗舰 4、巡洋舰 3、驱逐舰 3、"
            "护卫舰 2、潜艇 2，共 14 格；横竖摆放、互不重叠、可以相邻。玩家先开炮；"
            "命中后继续开炮，未命中换伙伴开炮。先把对方 5 艘战舰全部击沉的一方获胜。"
            "认输（concede）记负场；放弃本局（stop / abandon）不计胜负。"
        )
        coords = (
            "坐标：列 A–H 从左到右、行 1–8 从上到下；接口里 row、col 都从 0 开始。"
            "my_board：0 我方未挨打的空格、1 我方舰体未挨打、2 我方舰体被击中、3 我方被击空；"
            "enemy_board：0 未知、1 未命中、2 命中未沉、3 已击沉。"
        )
        protocol = (
            "操作（advance 接收 JSON 字符串或 dict）：{\"action\":\"reroll\"} 重新布阵（仅布阵阶段）；"
            "{\"action\":\"start\"} 开始作战（仅布阵阶段）；"
            "{\"action\":\"fire\",\"row\":r,\"col\":c} 开炮（r、c 为 0–7 的整数，仅作战阶段且轮到你）；"
            "{\"action\":\"concede\"} 认输（记 bot_won）；{\"action\":\"stop\"} 放弃本局（stopped，不计胜负）。"
            "界面：布阵阶段点“重新布阵”“开始作战”；作战阶段点“敌方海域”未探测格开炮，"
            "窄屏用“敌方海域/我方海域”标签切换；键盘方向键移动、Enter 开炮。"
        )
        if not _state_ok(data):
            return rules + coords + protocol + "当前局面：海图数据损坏，点“再来一局”重新布阵。"
        view = self._view(data)
        fleet_text = self._fleet_text(view)
        situation = (
            f"当前阶段：{view['stage']}（status={view['status']}，next={view['next']}）；"
            f"你已开炮 {view['shots']} 次、命中 {view['hits']} 次（准确率 {view['accuracy']}%），"
            f"伙伴已开炮 {view['ai_shots']} 次、命中 {view['ai_hits']} 次；"
            f"你方剩余 {view['my_remaining_ships']} 艘 / {view['my_remaining_cells']} 格，"
            f"敌方剩余 {view['enemy_remaining_ships']} 艘 / {view['enemy_remaining_cells']} 格；"
            f"最少炮击纪录：{view['best_shots'] if view['best_shots'] is not None else '暂无'}。"
            + fleet_text
        )
        return rules + coords + protocol + situation

    def _fleet_text(self, view):
        """Own fleet (public to the player) and enemy status without hidden cells."""
        parts = []
        mine = []
        for ship in view["my_fleet"]:
            cells = ship.get("cells") or []
            coords = "、".join(coord_text(cell[0], cell[1]) for cell in cells)
            state = "已击沉" if ship["sunk"] else f"中弹 {ship['hits']}/{ship['length']}"
            mine.append(f"{ship['name']}（{ship['length']} 格，{state}）：{coords}")
        if mine:
            parts.append("你的舰队：" + "；".join(mine) + "。")
        theirs = []
        for ship in view["enemy_fleet"]:
            state = "已击沉" if ship["sunk"] else f"中弹 {ship['hits']}/{ship['length']}，位置未明"
            theirs.append(f"{ship['name']}（{ship['length']} 格，{state}）")
        if theirs:
            parts.append("敌方舰队（只含公开信息，不要猜测未公开坐标）：" + "；".join(theirs) + "。")
        return "".join(parts)

    # ------------------------------------------------------------- projection
    def public(self, data, viewer="human"):
        """Explicit allowlisted, deep-copied public view; never leaks afloat ships.

        *viewer* is accepted for contract compatibility only: every viewer gets
        the same leak-free projection.
        """
        try:
            if _state_ok(data):
                return self._view(data)
        except Exception:  # noqa: BLE001 - a view must never crash the room
            pass
        return self._fallback_view(data)

    def _view(self, data):
        my_ships = _fleet_from_data(data["my_ships"])
        enemy_ships = _fleet_from_data(data["enemy_ships"])
        player_log = [{k: item[k] for k in ("row", "col")} for item in _log_from_data(data["player_log"])]
        ai_log = [{k: item[k] for k in ("row", "col")} for item in _log_from_data(data["ai_log"])]

        status = data["status"]
        finished = status in TERMINAL_STATUSES
        outcome = status if finished else ""
        next_side = "finished" if finished else ("human" if status == STATUS_PLACING else data["next"])
        if not finished and next_side not in ("human", "ai"):
            next_side = "human"

        my_cells = _fleet_cell_set(my_ships)
        enemy_cells = _fleet_cell_set(enemy_ships)
        player_tried = {(item["row"], item["col"]) for item in player_log}
        ai_tried = {(item["row"], item["col"]) for item in ai_log}
        player_hit_cells = player_tried & enemy_cells
        ai_hit_cells = ai_tried & my_cells

        my_sunk = {ship["id"] for ship in my_ships if _ship_cell_set(ship) <= ai_hit_cells}
        enemy_sunk = {ship["id"] for ship in enemy_ships if _ship_cell_set(ship) <= player_hit_cells}

        # ---- boards (copied cell by cell) --------------------------------
        my_board = [[MY_UNKNOWN] * SIZE for _ in range(SIZE)]
        for row, col in my_cells:
            my_board[row][col] = MY_SHIP
        for row, col in ai_hit_cells:
            my_board[row][col] = MY_SHIP_HIT
        for row, col in ai_tried - my_cells:
            my_board[row][col] = MY_MISS

        enemy_board = [[ENEMY_UNKNOWN] * SIZE for _ in range(SIZE)]
        for row, col in player_tried - enemy_cells:
            enemy_board[row][col] = ENEMY_MISS
        for row, col in player_hit_cells:
            owner = _ship_at(enemy_ships, row, col)
            enemy_board[row][col] = ENEMY_SUNK if owner["id"] in enemy_sunk else ENEMY_HIT

        # ---- fleets -------------------------------------------------------
        my_fleet = []
        for ship in my_ships:
            hits = len(_ship_cell_set(ship) & ai_hit_cells)
            my_fleet.append({
                "id": ship["id"], "name": ship["name"], "length": ship["length"],
                "cells": [[cell[0], cell[1]] for cell in ship["cells"]],
                "hits": hits, "sunk": ship["id"] in my_sunk, "remaining": ship["length"] - hits,
            })
        enemy_fleet = []
        for ship in enemy_ships:
            cells = _ship_cell_set(ship)
            hits = len(cells & player_hit_cells)
            sunk = ship["id"] in enemy_sunk
            entry = {"id": ship["id"], "name": ship["name"], "length": ship["length"],
                     "hits": hits, "sunk": sunk, "remaining": ship["length"] - hits}
            # Hidden cells only cross the boundary once the ship is sunk (then
            # every one of its cells is already a public hit).
            if sunk:
                entry["cells"] = [[cell[0], cell[1]] for cell in sorted(cells)]
            enemy_fleet.append(entry)

        shots = len(player_log)
        hits = len(player_hit_cells)
        ai_shots = len(ai_log)
        ai_hits = len(ai_hit_cells)
        accuracy = round(hits * 100 / shots) if shots else 0
        ai_accuracy = round(ai_hits * 100 / ai_shots) if ai_shots else 0

        end_reason = data.get("end_reason") if data.get("end_reason") in END_REASONS else ""
        if finished:
            end_reason = end_reason or _END_REASON_BY_STATUS.get(status, "abandoned")
        else:
            end_reason = ""
        # A shell "abandon" freezes the board but is not a result: never show a
        # last-shot highlight or a streak that could read like a win/loss story.
        abandoned = bool(finished and status == STATUS_STOPPED and end_reason == "abandoned")
        last_shot = None if abandoned else self._shot_view(player_log, -1, enemy_ships,
                                                          player_hit_cells, enemy_sunk)
        last_ai_shot = None if abandoned else self._shot_view(ai_log, -1, my_ships,
                                                              ai_hit_cells, my_sunk)

        best = _valid_best(data.get("best_shots"))
        new_best = bool(finished and status == STATUS_USER_WON and data.get("new_best_shots") is True
                        and best is not None)

        return {
            "game_name": self.name,
            "size": SIZE,
            "stage": data["stage"],
            "status": status,
            "next": next_side,
            "turn": next_side,
            "finished": finished,
            "outcome": outcome,
            "end_reason": end_reason,
            "my_board": my_board,
            "enemy_board": enemy_board,
            "my_fleet": my_fleet,
            "enemy_fleet": enemy_fleet,
            "my_remaining_ships": SHIPS_TOTAL - len(my_sunk),
            "my_remaining_cells": TOTAL_SHIP_CELLS - len(ai_hit_cells),
            "enemy_remaining_ships": SHIPS_TOTAL - len(enemy_sunk),
            "enemy_remaining_cells": TOTAL_SHIP_CELLS - len(player_hit_cells),
            "ships_total": SHIPS_TOTAL,
            "fleet_cells": TOTAL_SHIP_CELLS,
            "shots": shots,
            "hits": hits,
            "accuracy": accuracy,
            "ai_shots": ai_shots,
            "ai_hits": ai_hits,
            "ai_accuracy": ai_accuracy,
            "streak": 0 if abandoned else _trailing_hits(player_log, enemy_cells),
            "ai_streak": 0 if abandoned else _trailing_hits(ai_log, my_cells),
            "last_shot": last_shot,
            "last_ai_shot": last_ai_shot,
            "last_event": self._event_view(data),
            "event_seq": data["event_seq"],
            "best_shots": best,
            "new_best_shots": new_best,
            "hint": self._hint_text(data, status, next_side, finished, end_reason),
            "rules": self._rules_text(),
            "coordinates": self._coordinates_text(),
        }

    def _shot_view(self, log, index, ships, hit_cells, sunk_ids):
        """Describe one logged shot from derived (never stored-flag) facts."""
        if not log:
            return None
        seq = len(log) + index + 1 if index < 0 else index + 1
        item = log[index]
        row, col = item["row"], item["col"]
        ship = _ship_at(ships, row, col)
        hit = ship is not None
        sunk = bool(hit and ship["id"] in sunk_ids and _ship_cell_set(ship) <= hit_cells)
        ship_hits = len(_ship_cell_set(ship) & hit_cells) if hit else 0
        return {
            "seq": seq,
            "row": row,
            "col": col,
            "coord": coord_text(row, col),
            "hit": hit,
            "sunk": sunk,
            "ship": ship["name"] if hit else None,
            "ship_id": ship["id"] if hit else None,
            "ship_length": ship["length"] if hit else None,
            "ship_hits": ship_hits if hit else 0,
        }

    def _event_view(self, data):
        raw = data.get("last_event") if isinstance(data.get("last_event"), dict) else {}
        event = {}
        seq = raw.get("seq")
        event["seq"] = seq if is_plain_int(seq) and seq >= 0 else data.get("event_seq", 0)
        kind = raw.get("type")
        event["type"] = kind if isinstance(kind, str) and kind in {
            "new_game", "reroll", "start", "fire", "ai_fire", "concede", "stop", "abandon"} else "unknown"
        actor = raw.get("actor")
        event["actor"] = actor if actor in ("human", "ai", "system") else "system"
        if "row" in raw or "col" in raw:
            row, col = raw.get("row"), raw.get("col")
            if _in_bounds(row, col):
                event["row"] = row
                event["col"] = col
                event["coord"] = coord_text(row, col)
                event["hit"] = bool(raw.get("hit"))
                event["sunk"] = bool(raw.get("sunk"))
                ship_id = raw.get("ship_id")
                if is_plain_int(ship_id) and 0 <= ship_id < SHIPS_TOTAL:
                    event["ship_id"] = ship_id
                    event["ship"] = FLEET_NAMES[ship_id]
                else:
                    event["ship"] = None
        outcome = raw.get("outcome")
        if outcome in ("user_won", "bot_won", "stopped"):
            event["outcome"] = outcome
        stage = raw.get("stage")
        if stage in STAGES:
            event["stage"] = stage
        return event

    @staticmethod
    def _rules_text():
        return ("8×8 海图；双方各有 5 艘战舰：旗舰 4 格、巡洋舰 3 格、驱逐舰 3 格、"
                "护卫舰 2 格、潜艇 2 格（共 14 格），横竖摆放、互不重叠、可以相邻。"
                "你先开炮：命中可继续开炮，未中换伙伴开炮；先把对方 5 艘战舰全部击沉即获胜。"
                "命中后你仍继续开炮；最少炮击纪录只统计获胜时的开炮数。")

    @staticmethod
    def _coordinates_text():
        return ("列 A–H 从左到右，行 1–8 从上到下；接口 row、col 从 0 开始，coord = 列字母 + (row+1)。"
                "my_board：0 未挨打的空格、1 我方舰体未挨打、2 我方舰体被击中、3 我方被击空；"
                "enemy_board：0 未知、1 未命中、2 命中未沉、3 已击沉。")

    @staticmethod
    def _hint_text(data, status, next_side, finished, end_reason=""):
        if finished:
            if end_reason == "abandoned":
                return "这一局已经放下了；点“再来一局”可以重新布阵。"
            return "这一局已经结束，点“再来一局”重新布阵。"
        if status == STATUS_PLACING:
            return "点“重新布阵”可以换一套阵型；满意后点“开始作战”。"
        if next_side == "ai":
            return "伙伴正在瞄准，等这一炮打完就轮到你。"
        return "点击敌方海域里还没探测的格子开炮；命中后还能继续开炮。"

    def _result_line(self, data):
        """One-sentence result summary from private state (no hidden cells)."""
        view = self._view(data) if _state_ok(data) else None
        if view is None:
            return "海图数据已损坏。"
        status = view["status"]
        if status == STATUS_USER_WON:
            return (f"你击沉了敌方全部 5 艘战舰，用 {view['shots']} 炮、"
                    f"命中 {view['hits']} 次（准确率 {view['accuracy']}%）。")
        if status == STATUS_BOT_WON:
            if view["end_reason"] == "conceded":
                return (f"你认输了，这局算伙伴获胜。你开了 {view['shots']} 炮、命中 {view['hits']} 次，"
                        f"敌方还剩 {view['enemy_remaining_ships']} 艘 / {view['enemy_remaining_cells']} 格。")
            return (f"你的舰队被击沉了：伙伴开了 {view['ai_shots']} 炮、命中 {view['ai_hits']} 次，"
                    f"击沉你全部 5 艘战舰。你开了 {view['shots']} 炮、命中 {view['hits']} 次。")
        return (f"这局先放下了（不算胜负）：你开了 {view['shots']} 炮、命中 {view['hits']} 次，"
                f"敌方还剩 {view['enemy_remaining_ships']} 艘 / {view['enemy_remaining_cells']} 格，"
                f"你的舰队还剩 {view['my_remaining_ships']} 艘 / {view['my_remaining_cells']} 格。")

    def _fallback_view(self, data):
        """Safe already-stopped view for a damaged save (deterministic layout)."""
        best = _previous_best(data) if isinstance(data, dict) else None
        state = _fresh_state(random.Random(0), best)
        view = self._view(state)
        view.update({
            "stage": STAGE_PLACING,
            "status": STATUS_STOPPED,
            "next": "finished",
            "turn": "finished",
            "finished": True,
            "outcome": "stopped",
            "end_reason": "corrupt_state",
            "hint": "这局的海图数据好像损坏了，点“再来一局”重新布阵吧。",
            "last_event": {"seq": 0, "type": "unknown", "actor": "system"},
            "new_best_shots": False,
        })
        return view

    # ------------------------------------------------------------- room hooks
    def ai_delay(self, data):
        """Seconds until the companion's next shot, or ``None`` otherwise."""
        if not isinstance(data, dict):
            return None
        if data.get("stage") != STAGE_BATTLE or data.get("status") != STATUS_PLAYING:
            return None
        if data.get("next") != "ai":
            return None
        log = data.get("ai_log")
        if isinstance(log, list) and log and isinstance(log[-1], dict):
            row, col = log[-1].get("row"), log[-1].get("col")
            my_ships = _fleet_from_data(data.get("my_ships"))
            if my_ships is not None and _in_bounds(row, col) and _ship_at(my_ships, row, col) is not None:
                return AI_DELAY_HIT
        return AI_DELAY

    # ----------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        """Apply one JSON action from the human side; illegal actions are no-ops."""
        if not isinstance(data, dict):
            return Turn(_BROKEN_TEXT, "relaxed", generated=True)
        payload = parse_action(text)
        if payload is None:
            return Turn("这一步的输入无法识别，海图没有任何变化。" + _INVALID_ACTION_TEXT, generated=True)
        action = payload.get("action")
        if not isinstance(action, str) or action not in ACTIONS:
            return Turn(_INVALID_ACTION_TEXT + "这一步没有改变战局。", generated=True)
        if not _state_ok(data):
            return Turn(_BROKEN_TEXT, "relaxed", generated=True)
        if action == "concede":
            return self.concede(data)
        if action == "stop":
            return self.abandon(data)
        if action == "reroll":
            return self._reroll(data, rng)
        if action == "start":
            return self._start(data)
        return self._fire(data, payload.get("row"), payload.get("col"))

    @staticmethod
    def _terminal_turn(data):
        status = data["status"]
        facts = {
            STATUS_USER_WON: "这一局你已经赢了，点“再来一局”可以重新布阵再战。",
            STATUS_BOT_WON: "这一局伙伴已经获胜，点“再来一局”可以重新布阵再战。",
            STATUS_STOPPED: "这一局已经收起来了，点“再来一局”可以重新布阵再战。",
        }.get(status, _FINISHED_TEXT)
        return Turn(facts + "这一步没有改变战局。", "relaxed", True, status, generated=True)

    def _reroll(self, data, rng):
        status = data["status"]
        if status in TERMINAL_STATUSES:
            return self._terminal_turn(data)
        if data["stage"] != STAGE_PLACING:
            return Turn("已经开战了，布阵阶段已经结束，不能再重新布阵。这一炮还没打，海图没有变化。",
                        generated=True)
        avoid_key = _layout_key(_fleet_from_data(data["my_ships"]))
        new_ships = _place_avoiding(rng if rng is not None else random.Random(), avoid_key)
        data["my_ships"] = new_ships
        # A fresh formation starts with a clean slate; the record is kept.
        data["player_log"] = []
        data["ai_log"] = []
        data["end_reason"] = ""
        data["new_best_shots"] = False
        seq = _next_seq(data)
        data["last_event"] = {"seq": seq, "type": "reroll", "actor": "human", "stage": STAGE_PLACING}
        return Turn(
            "已重新布阵：你的 5 艘战舰换了一套新位置（旗舰 4、巡洋舰 3、驱逐舰 3、护卫舰 2、潜艇 2，"
            "共 14 格）。伙伴的舰队还稳稳藏在海图另一侧。满意就点“开始作战”，想再换也可以继续“重新布阵”。",
            "playful", generated=True,
        )

    def _start(self, data):
        status = data["status"]
        if status in TERMINAL_STATUSES:
            return self._terminal_turn(data)
        if data["stage"] != STAGE_PLACING:
            return Turn("作战已经开始啦，直接在“敌方海域”点一格开炮吧。这一步没有改动作战状态。",
                        generated=True)
        data["stage"] = STAGE_BATTLE
        data["status"] = STATUS_PLAYING
        data["next"] = "human"
        data["outcome"] = ""
        data["end_reason"] = ""
        data["new_best_shots"] = False
        seq = _next_seq(data)
        data["last_event"] = {"seq": seq, "type": "start", "actor": "human", "stage": STAGE_BATTLE}
        best = _valid_best(data.get("best_shots"))
        record = (f"你的最少炮击纪录是 {best} 炮。" if best is not None
                  else "还没有最少炮击纪录，第一场胜利就会写下一个。")
        return Turn(
            "作战开始！你先开炮：在“敌方海域”点一个还没探测的格子。命中后可以继续开炮，"
            "未命中就轮到伙伴。敌方 5 艘战舰共 14 格，全部击沉就获胜。" + record,
            "playful", generated=True,
        )

    def _fire(self, data, row, col):
        status = data["status"]
        if status in TERMINAL_STATUSES:
            return self._terminal_turn(data)
        if data["stage"] != STAGE_BATTLE:
            return Turn("现在还在布阵阶段，先点“开始作战”才能开炮。这一步没有改变战局。",
                        generated=True)
        if not is_plain_int(row) or not is_plain_int(col):
            return Turn("坐标格式不对：row、col 都要是 0–7 的整数，"
                        "例如 {\"action\":\"fire\",\"row\":2,\"col\":3} 就是 C3。这一步没有改变战局。",
                        generated=True)
        if not (0 <= row < SIZE and 0 <= col < SIZE):
            return Turn("坐标越界了：行、列都要在 0–7 之间（海图上就是 A1–H8）。这一步没有改变战局。",
                        generated=True)
        if data["next"] != "human":
            return Turn("伙伴还在瞄准，等它这一炮打完再轮到你开炮。这一步没有改变战局。",
                        generated=True)
        label = coord_text(row, col)
        tried = {(item["row"], item["col"]) for item in data["player_log"]}
        if (row, col) in tried:
            return Turn(f"{label} 已经打过了，换一个还没探测的格子吧。这一步没有改变战局。",
                        generated=True)
        if len(tried) >= SHOTS_MAX:
            return Turn("海图上已经没有可以再开炮的格子了。这一步没有改变战局。", generated=True)

        enemy_ships = _fleet_from_data(data["enemy_ships"])
        enemy_cells = _fleet_cell_set(enemy_ships)
        data["player_log"].append({"row": row, "col": col})
        hits_now = tried | {(row, col)}
        hits_now &= enemy_cells
        sunk_ships = [ship for ship in enemy_ships if _ship_cell_set(ship) <= hits_now]
        sunk_ids = {ship["id"] for ship in sunk_ships}
        ship = _ship_at(enemy_ships, row, col)
        hit = ship is not None
        just_sunk = bool(hit and ship["id"] in sunk_ids)
        ship_hits = len(_ship_cell_set(ship) & hits_now) if hit else 0
        seq = _next_seq(data)
        event = {"seq": seq, "type": "fire", "actor": "human", "row": row, "col": col,
                 "coord": label, "hit": hit, "sunk": just_sunk,
                 "ship": ship["name"] if hit else None, "ship_id": ship["id"] if hit else None}
        shots = len(data["player_log"])
        hits = len(hits_now)
        accuracy = round(hits * 100 / shots) if shots else 0

        # ---- win -----------------------------------------------------------
        if len(sunk_ships) >= SHIPS_TOTAL:
            data["status"] = STATUS_USER_WON
            data["outcome"] = STATUS_USER_WON
            data["next"] = "finished"
            data["end_reason"] = "fleet_destroyed"
            best_before = _valid_best(data.get("best_shots"))
            new_best = best_before is None or shots < best_before
            if new_best:
                data["best_shots"] = shots
                data["new_best_shots"] = True
                if best_before is None:
                    record_line = f"首次写下最少炮击纪录：{shots} 炮！"
                else:
                    record_line = f"刷新了最少炮击纪录：{shots} 炮（原来 {best_before} 炮）！"
            else:
                data["new_best_shots"] = False
                record_line = f"最少炮击纪录仍是 {best_before} 炮，这次没有刷新。"
            event["outcome"] = STATUS_USER_WON
            data["last_event"] = event
            facts = (
                f"全部击沉！你在 {label} 打中了敌方{ship['name']}，敌方 5 艘战舰 14 格全灭。"
                f"你用 {shots} 炮、命中 {hits} 次（准确率 {accuracy}%），赢下这局。"
                + record_line + "点“再来一局”会重新布阵，并保留最少炮击纪录。"
            )
            return Turn(facts, "impressed", True, STATUS_USER_WON, generated=True)

        data["last_event"] = event
        if hit:
            data["next"] = "human"
            streak = _trailing_hits(data["player_log"], enemy_cells)
            remaining_ships = SHIPS_TOTAL - len(sunk_ships)
            remaining_cells = TOTAL_SHIP_CELLS - hits
            if just_sunk:
                lead = (f"命中！{label} 打中了敌方{ship['name']}，直接击沉（{ship['length']} 格）！"
                        f"敌方还剩 {remaining_ships} 艘战舰、{remaining_cells} 格。")
            else:
                lead = (f"命中！{label} 打中了敌方{ship['name']}（{ship_hits}/{ship['length']}）。"
                        f"敌方还剩 {remaining_ships} 艘战舰、{remaining_cells} 格。")
            streak_line = f"已经连中 {streak} 炮，" if streak >= 2 else ""
            return Turn(lead + streak_line + "你还能继续开炮。", "playful", generated=True)

        data["next"] = "ai"
        return Turn(f"{label} 落空，海面只漾开一圈涟漪。轮到伙伴开炮……", "playful", generated=True)

    def abandon(self, data):
        """Shell "放弃本局" / idle expiry: put the round away as ``stopped``.

        This is deliberately *not* :meth:`concede`: abandoning is not a forfeit,
        so the outcome stays ``stopped`` (no win, no loss, no record change).
        The remaining board is frozen for the saved snapshot, but misleading
        "last shot"/streak fields are cleared and ``last_event.type`` becomes
        ``abandon``.  An already finished game keeps its original result.
        """
        if not _state_ok(data):
            return Turn(_BROKEN_TEXT, "relaxed", True, STATUS_STOPPED, generated=True)
        status = data["status"]
        if status in TERMINAL_STATUSES:
            return self._terminal_turn(data)
        data["status"] = STATUS_STOPPED
        data["outcome"] = STATUS_STOPPED
        data["next"] = "finished"
        data["end_reason"] = "abandoned"
        data["new_best_shots"] = False
        seq = _next_seq(data)
        data["last_event"] = {"seq": seq, "type": "abandon", "actor": "system", "outcome": STATUS_STOPPED}
        view = self._view(data)
        line = (f"你开了 {view['shots']} 炮、命中 {view['hits']} 次；敌方还剩 "
                f"{view['enemy_remaining_ships']} 艘 / {view['enemy_remaining_cells']} 格，"
                f"你的舰队还剩 {view['my_remaining_ships']} 艘 / {view['my_remaining_cells']} 格。")
        return Turn(
            "好，这局海战棋先放下了——放弃本局不算胜负，也不记负场。" + line
            + "想再玩时点“再来一局”，会重新布阵并保留最少炮击纪录。",
            "relaxed", True, STATUS_STOPPED, generated=True,
        )

    # --------------------------------------------------------------------- AI
    def _ai_knowledge(self, data):
        """Everything the AI is allowed to know, derived from its own shots."""
        my_ships = _fleet_from_data(data["my_ships"])
        tried = {(item["row"], item["col"]) for item in _log_from_data(data["ai_log"])}
        own_cells = _fleet_cell_set(my_ships)
        hits = tried & own_cells
        sunk_cells = set()
        remaining_lengths = []
        for ship in my_ships:
            cells = _ship_cell_set(ship)
            if cells <= hits:
                sunk_cells |= cells
            else:
                remaining_lengths.append(ship["length"])
        return tried, hits, sunk_cells, remaining_lengths

    async def ai_turn(self, data, rng, speak):
        """Fire one shot for the companion using only its own public knowledge."""
        if not _state_ok(data):
            return Turn(_BROKEN_TEXT, "relaxed", generated=True)
        status = data["status"]
        if status in TERMINAL_STATUSES:
            return Turn("这一局已经结束了，想再玩可以点“再来一局”重新布阵。",
                        "relaxed", True, status, generated=True)
        if data["stage"] != STAGE_BATTLE:
            return Turn("现在还在布阵阶段，伙伴不会先开炮。", generated=True)
        if data["next"] != "ai":
            return Turn("还没轮到伙伴开炮，轮到你先在“敌方海域”选一格。", generated=True)

        tried, own_hits, sunk_cells, remaining_lengths = self._ai_knowledge(data)
        open_hits = own_hits - sunk_cells
        unavailable = (tried - own_hits) | sunk_cells
        target = choose_shot(tried, unavailable, open_hits, remaining_lengths)
        if target is None:
            remaining = [(r, c) for r in range(SIZE) for c in range(SIZE) if (r, c) not in tried]
            if not remaining:
                return Turn("海图上已经没有可以开炮的格子了。", "relaxed", generated=True)
            target = remaining[0]
        row, col = target
        label = coord_text(row, col)

        my_ships = _fleet_from_data(data["my_ships"])
        my_cells = _fleet_cell_set(my_ships)
        data["ai_log"].append({"row": row, "col": col})
        tried_now = tried | {(row, col)}
        hits_now = tried_now & my_cells
        sunk_ships = [ship for ship in my_ships if _ship_cell_set(ship) <= hits_now]
        sunk_ids = {ship["id"] for ship in sunk_ships}
        ship = _ship_at(my_ships, row, col)
        hit = ship is not None
        just_sunk = bool(hit and ship["id"] in sunk_ids)
        ship_hits = len(_ship_cell_set(ship) & hits_now) if hit else 0
        seq = _next_seq(data)
        event = {"seq": seq, "type": "ai_fire", "actor": "ai", "row": row, "col": col,
                 "coord": label, "hit": hit, "sunk": just_sunk,
                 "ship": ship["name"] if hit else None, "ship_id": ship["id"] if hit else None}

        # ---- the human fleet is gone ---------------------------------------
        if len(sunk_ships) >= SHIPS_TOTAL:
            data["status"] = STATUS_BOT_WON
            data["outcome"] = STATUS_BOT_WON
            data["next"] = "finished"
            data["end_reason"] = "fleet_lost"
            data["new_best_shots"] = False
            event["outcome"] = STATUS_BOT_WON
            data["last_event"] = event
            view = self._view(data)
            return Turn(
                f"伙伴在 {label} 开炮：命中了你的{ship['name']}，你的 5 艘战舰全部被击沉，这局伙伴获胜。"
                f"你开了 {view['shots']} 炮、命中 {view['hits']} 次（准确率 {view['accuracy']}%），"
                f"伙伴用了 {view['ai_shots']} 炮。点“再来一局”重新布阵再战吧。",
                "smug", True, STATUS_BOT_WON, generated=True,
            )

        data["last_event"] = event
        if hit:
            data["next"] = "ai"
            streak = _trailing_hits(data["ai_log"], my_cells)
            remaining_ships = SHIPS_TOTAL - len(sunk_ships)
            remaining_cells = TOTAL_SHIP_CELLS - len(hits_now)
            if just_sunk:
                lead = (f"伙伴在 {label} 开炮：命中了你的{ship['name']}，直接击沉（{ship['length']} 格）！"
                        f"你的舰队还剩 {remaining_ships} 艘、{remaining_cells} 格。")
            else:
                lead = (f"伙伴在 {label} 开炮：命中了你的{ship['name']}（{ship_hits}/{ship['length']}）。"
                        f"你的舰队还剩 {remaining_ships} 艘、{remaining_cells} 格。")
            streak_line = f"伙伴已经连中 {streak} 炮，" if streak >= 2 else ""
            return Turn(lead + streak_line + "伙伴继续开炮。", "playful", generated=True)

        data["next"] = "human"
        view = self._view(data)
        enemy_remaining_ships = view["enemy_remaining_ships"]
        enemy_remaining_cells = view["enemy_remaining_cells"]
        return Turn(
            f"伙伴在 {label} 开炮：落空。你的舰队安然无恙，敌方还剩 {enemy_remaining_ships} 艘、"
            f"{enemy_remaining_cells} 格。轮到你开炮！",
            "playful", generated=True,
        )

    # ------------------------------------------------------------------- hint
    def hint(self, data):
        """Suggest the next human shot using only the public projection."""
        if not _state_ok(data):
            return Turn(_BROKEN_TEXT, "relaxed", generated=True)
        status = data["status"]
        if status in TERMINAL_STATUSES:
            return Turn(_FINISHED_TEXT, "relaxed", True, status, generated=True)
        if data["stage"] != STAGE_BATTLE or status == STATUS_PLACING:
            return Turn("现在还在布阵阶段：点“重新布阵”可以换阵型，点“开始作战”后才会开炮。"
                        "想找下一炮的位置，开战后再点“提示”就好。", generated=True)
        if data["next"] != "human":
            return Turn("伙伴正在瞄准，等它这一炮打完再给你提示。", generated=True)

        view = self.public(data)
        board = view.get("enemy_board") if isinstance(view, dict) else None
        tried, unavailable, open_hits = set(), set(), set()
        if isinstance(board, list) and len(board) == SIZE:
            for row in range(SIZE):
                line = board[row] if isinstance(board[row], list) else []
                for col in range(SIZE):
                    code = line[col] if col < len(line) else 0
                    cell = (row, col)
                    if code == ENEMY_MISS:
                        tried.add(cell)
                        unavailable.add(cell)
                    elif code == ENEMY_HIT:
                        tried.add(cell)
                        open_hits.add(cell)
                    elif code == ENEMY_SUNK:
                        tried.add(cell)
                        unavailable.add(cell)
        lengths = []
        for ship in view.get("enemy_fleet", []) if isinstance(view, dict) else []:
            if isinstance(ship, dict) and ship.get("sunk") is not True:
                length = ship.get("length")
                if is_plain_int(length) and 1 <= length <= SIZE:
                    lengths.append(length)
        target = choose_shot(tried, unavailable, open_hits, lengths)
        if target is None:
            return Turn("海图上已经没有可以开炮的格子了，稍等这一局结算。", generated=True)
        label = coord_text(target[0], target[1])
        if open_hits:
            return Turn(
                f"提示：可以往 {label} 开炮。那里紧挨着已经命中的格子，是剩余舰体最可能延伸到的位置——"
                "沿着命中点的同一行或同一列接着找，更容易把一艘船整条摸出来。"
                "（建议只看公开的命中与未命中，不会偷看敌舰。）",
                generated=True,
            )
        return Turn(
            f"提示：可以往 {label} 开炮。按剩下的舰长和已经排除的格子来算，这一格在奇偶搜索里最值得先查；"
            "没打中也能帮你排除一串位置。（建议只看公开的命中与未命中，不会偷看敌舰。）",
            generated=True,
        )

    # ----------------------------------------------------------------- concede
    def concede(self, data):
        """Forfeit (single player / co-op team): the companion wins as ``bot_won``."""
        if not _state_ok(data):
            return Turn(_BROKEN_TEXT, "relaxed", generated=True)
        status = data["status"]
        if status in TERMINAL_STATUSES:
            return self._terminal_turn(data)
        data["status"] = STATUS_BOT_WON
        data["outcome"] = STATUS_BOT_WON
        data["next"] = "finished"
        data["end_reason"] = "conceded"
        data["new_best_shots"] = False
        seq = _next_seq(data)
        data["last_event"] = {"seq": seq, "type": "concede", "actor": "human", "outcome": STATUS_BOT_WON}
        return Turn(
            "你认输了，这局算伙伴获胜（计入负场）。" + self._result_line(data)
            + "点“再来一局”会重新布阵，保留最少炮击纪录。",
            "relaxed", True, STATUS_BOT_WON, generated=True,
        )

    # ---------------------------------------------------------------- describe
    def describe_action(self, data, text):
        """Human-readable activity line for the shared conversation."""
        payload = parse_action(text)
        if payload is None:
            return "尝试操作海战棋（这一步的输入无法识别）"
        action = payload.get("action")
        if action == "reroll":
            return "重新布置自己的舰队"
        if action == "start":
            return "开始作战"
        if action == "concede":
            return "认输（这局算伙伴获胜）"
        if action == "stop":
            return "放弃本局（不计胜负）"
        if action == "fire":
            row, col = payload.get("row"), payload.get("col")
            if _in_bounds(row, col):
                return f"在 {coord_text(row, col)} 开炮"
            return "尝试在敌方海域开炮（坐标无效）"
        return "尝试操作海战棋（无法识别的动作）"

    # ------------------------------------------------------------------- scene
    def scene_details(self, view):
        """Committed, chat-safe facts derived only from a public view."""
        if not isinstance(view, dict) or not view:
            return None
        size = view.get("size") if view.get("size") == SIZE else SIZE
        status = view.get("status") if view.get("status") in STATUSES else STATUS_PLAYING
        stage = view.get("stage") if view.get("stage") in STAGES else (
            STAGE_PLACING if status == STATUS_PLACING else STAGE_BATTLE)
        finished = bool(view.get("finished") is True or status in TERMINAL_STATUSES)
        outcome = status if status in TERMINAL_STATUSES else ""
        next_side = "finished" if finished else ("ai" if view.get("next") == "ai" else "human")

        def count(name, default=0):
            value = view.get(name)
            return value if is_plain_int(value) and value >= 0 else default

        shots = count("shots")
        hits = count("hits")
        accuracy = count("accuracy")
        my_ships = count("my_remaining_ships", SHIPS_TOTAL)
        my_cells = count("my_remaining_cells", TOTAL_SHIP_CELLS)
        enemy_ships = count("enemy_remaining_ships", SHIPS_TOTAL)
        enemy_cells = count("enemy_remaining_cells", TOTAL_SHIP_CELLS)
        best = _valid_best(view.get("best_shots"))

        def shot(raw):
            if not isinstance(raw, dict):
                return None
            row, col = raw.get("row"), raw.get("col")
            if not _in_bounds(row, col):
                return None
            ship = raw.get("ship")
            return {
                "coord": coord_text(row, col),
                "hit": raw.get("hit") is True,
                "sunk": raw.get("sunk") is True,
                "ship": ship if isinstance(ship, str) and ship in FLEET_NAMES else "",
            }

        last_shot = shot(view.get("last_shot"))
        last_ai_shot = shot(view.get("last_ai_shot"))

        if finished:
            if status == STATUS_USER_WON:
                summary = (f"海战棋获胜：你用了 {shots} 炮、命中 {hits} 次（准确率 {accuracy}%），"
                           f"击沉敌方全部 5 艘战舰。")
            elif status == STATUS_BOT_WON:
                reason = view.get("end_reason")
                if reason == "conceded":
                    summary = (f"海战棋认输：伙伴获胜。你开了 {shots} 炮、命中 {hits} 次，"
                               f"敌方还剩 {enemy_ships} 艘 / {enemy_cells} 格。")
                else:
                    summary = (f"海战棋落败：伙伴击沉了你全部 5 艘战舰。你开了 {shots} 炮、"
                               f"命中 {hits} 次，敌方还剩 {enemy_ships} 艘 / {enemy_cells} 格。")
            else:
                summary = (f"海战棋已放弃（不算胜负）：你开了 {shots} 炮、命中 {hits} 次，敌方还剩 {enemy_ships} 艘 / "
                           f"{enemy_cells} 格，你的舰队还剩 {my_ships} 艘 / {my_cells} 格。")
        elif stage == STAGE_PLACING:
            summary = "海战棋布阵中：你的 5 艘战舰（共 14 格）已布好，等待你重新布阵或开始作战。"
        elif next_side == "ai":
            summary = (f"海战棋作战中：你已开炮 {shots} 次、命中 {hits} 次（准确率 {accuracy}%）；"
                       f"敌方还剩 {enemy_ships} 艘 / {enemy_cells} 格，你的舰队还剩 {my_ships} 艘 / {my_cells} 格；"
                       "现在轮到伙伴开炮。")
        else:
            summary = (f"海战棋作战中：你已开炮 {shots} 次、命中 {hits} 次（准确率 {accuracy}%）；"
                       f"敌方还剩 {enemy_ships} 艘 / {enemy_cells} 格，你的舰队还剩 {my_ships} 艘 / {my_cells} 格；"
                       "现在轮到你开炮。")
        if finished and best is not None and status == STATUS_USER_WON:
            summary += f"最少炮击纪录：{best} 炮" + ("（本局刷新）" if view.get("new_best_shots") is True else "") + "。"

        return {
            "size": size,
            "stage": stage,
            "status": status,
            "outcome": outcome,
            "finished": finished,
            "next": next_side,
            "player_ships_remaining": my_ships,
            "player_cells_remaining": my_cells,
            "enemy_ships_remaining": enemy_ships,
            "enemy_cells_remaining": enemy_cells,
            "shots": shots,
            "hits": hits,
            "accuracy": accuracy,
            "ai_shots": count("ai_shots"),
            "ai_hits": count("ai_hits"),
            "best_shots": best,
            "new_best_shots": bool(view.get("new_best_shots") is True),
            "last_shot": last_shot,
            "last_ai_shot": last_ai_shot,
            "summary": summary,
        }


__all__ = [
    "AI_DELAY", "AI_DELAY_HIT", "BATTLESHIP_KEYS", "BattleshipGame", "ENEMY_HIT", "ENEMY_MISS",
    "ENEMY_SUNK", "ENEMY_UNKNOWN", "EVENT_PUBLIC_KEYS", "FILES", "FLEET_LENGTHS", "FLEET_NAMES",
    "FLEET_PUBLIC_KEYS", "FLEET_SPECS", "GAME_KEY", "GAME_NAME", "MY_MISS", "MY_SHIP",
    "MY_SHIP_HIT", "MY_UNKNOWN", "PUBLIC_KEYS", "SHIPS_TOTAL", "SHOT_PUBLIC_KEYS",
    "SIZE", "STAGES", "STATUSES", "STATUS_BOT_WON", "STATUS_PLAYING", "STATUS_PLACING",
    "STATUS_STOPPED", "STATUS_USER_WON", "TERMINAL_STATUSES", "TOTAL_SHIP_CELLS", "choose_shot",
    "coord_text", "is_plain_int", "parse_action",
]
