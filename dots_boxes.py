"""点格棋 (Dots and Boxes): rules, projection and a bounded local opponent.

Two board sizes are offered:

* ``classic`` — 3×3 boxes on a 4×4 dot grid (24 edges, 9 boxes), the default;
* ``expert`` — 4×4 boxes on a 5×5 dot grid (40 edges, 16 boxes).

A round starts in ``ready``; the first line locks the difficulty.  A web move
is a tiny JSON object ``{"row": r, "col": c, "dir": "h" | "v"}`` where h is the
edge ``(r,c)-(r,c+1)`` and v is ``(r,c)-(r+1,c)`` (both 0-based).  The same
payload with ``"action": "line"`` is accepted as a convenience.  A difficulty
switch before the first line is ``{"action": "level", "value": "classic" |
"expert"}`` (``{"level": "expert"}`` also works).  Anything else — broken
JSON, booleans or floats for coordinates, extra keys, out-of-range or already
drawn edges, a move attempted out of turn, a level switch after the first
line — is rejected with a friendly Turn and leaves the state untouched.

Drawing the last missing edge of one or two boxes scores those boxes and the
same side moves again; a line that completes no box passes the turn.  When
all boxes have an owner the higher score wins (``user_won`` / ``bot_won``),
equal scores are a ``draw`` and a concession is ``stopped`` in solo.  In a
PvP room (``data["pvp"] is True``) the two seats are the two rule sides:
``next == "human"`` is seat 0 (gold lines, first mover), ``next == "ai"`` is
seat 1 (ink-green lines, second mover); the local AI never plays there.

The browser only sees :meth:`DotsBoxesGame.public`, an explicit allowlist.
Private data (search scores, node counts, AI bookkeeping) never leaves the
module.  The local AI is deterministic and bounded: it always captures a
box that can be completed, otherwise prefers a safe edge, and when every
line would give something away it runs a small alpha-beta search under a
strict node budget.
"""

import asyncio
import copy
import json

from .game_api import BOARD_GAMES, Game, Turn

# --------------------------------------------------------------------- levels
DIFFICULTY_ORDER = ("classic", "expert")
DEFAULT_DIFFICULTY = "classic"
DIFFICULTIES = {
    "classic": {
        "key": "classic",
        "name": "经典 3×3",
        "label": "经典 3×3",
        "size": 3,
        "boxes": 9,
        "edges": 24,
        "blurb": "3×3 方框 · 4×4 点阵",
    },
    "expert": {
        "key": "expert",
        "name": "挑战 4×4",
        "label": "挑战 4×4",
        "size": 4,
        "boxes": 16,
        "edges": 40,
        "blurb": "4×4 方框 · 5×5 点阵",
    },
}
_DIFFICULTY_ALIASES = {
    "classic": "classic", "easy": "classic", "3x3": "classic", "3": "classic",
    "经典": "classic", "经典3x3": "classic",
    "expert": "expert", "hard": "expert", "challenge": "expert", "4x4": "expert",
    "4": "expert", "挑战": "expert", "挑战4x4": "expert",
}

SIDES = ("human", "ai")
STATUSES = ("ready", "playing", "user_won", "bot_won", "draw", "stopped")
TERMINAL = ("user_won", "bot_won", "draw", "stopped")
RESULT_OUTCOMES = ("user_won", "bot_won", "draw")

#: Seconds the room worker waits before each solo AI line (0.35–0.6s band).
AI_DELAY = 0.45
#: Iterative-deepening cap and a hard node budget for the sacrifice search.
SEARCH_DEPTH = 8
NODE_LIMIT = 2600

_BROKEN_STATE_TEXT = (
    "这一局的棋盘记录有点对不上，暂时没法继续。点“再来一局”重新开一局吧。"
)

# ------------------------------------------------------------------ public keys
SOLO_PUBLIC_KEYS = frozenset({
    "size", "box_rows", "box_cols", "dot_rows", "dot_cols",
    "difficulty", "difficulty_name", "difficulties",
    "h", "v", "h_edges", "v_edges", "owners", "boxes",
    "scores", "box_total", "boxes_claimed", "boxes_left",
    "next", "turn", "move_count", "status", "finished", "outcome",
    "moves", "last_move", "last_event", "rules", "coordinates",
})
PVP_PUBLIC_KEYS = SOLO_PUBLIC_KEYS | {"pvp", "seat_names", "seat_scores"}

_EVENT_TYPES = ("start", "level", "line", "concede", "stopped")


# --------------------------------------------------------------------- helpers
def normalize_difficulty(value):
    """Return the canonical level id for *value*, or None when unknown."""
    if not isinstance(value, str):
        return None
    return _DIFFICULTY_ALIASES.get(value.strip().lower())


def _clean_seat_names(value):
    """Return exactly two trimmed seat names, keeping blanks as blanks."""
    names = []
    if isinstance(value, (list, tuple)):
        for item in list(value)[:2]:
            names.append(item.strip() if isinstance(item, str) and item.strip() else "")
    while len(names) < 2:
        names.append("")
    return names


def _seat_names(data):
    """Human-readable names for seat 0 (gold) and seat 1 (ink-green)."""
    names = _clean_seat_names(data.get("seat_names") if isinstance(data, dict) else None)
    return [names[0] or "玩家 1", names[1] or "玩家 2"]


def _next_for_outcome(outcome):
    """``next`` value kept on a terminal board (mirrors the board-game idiom)."""
    return "ai" if outcome == "user_won" else "human"


def _edge_label(row, col, direction):
    """Short one-based description used in chat facts and aria-labels."""
    if direction == "h":
        return f"第 {row + 1} 行第 {col + 1} 列的点向右"
    return f"第 {row + 1} 行第 {col + 1} 列的点向下"


def _edge_long(row, col, direction):
    """Longer one-based description with both endpoints."""
    if direction == "h":
        return (f"从第 {row + 1} 行第 {col + 1} 列的点连到"
                f"第 {row + 1} 行第 {col + 2} 列的点")
    return (f"从第 {row + 1} 行第 {col + 1} 列的点连到"
            f"第 {row + 2} 行第 {col + 1} 列的点")


def _edge_in_bounds(size, row, col, direction):
    if type(row) is not int or type(col) is not int:
        return False
    if direction == "h":
        return 0 <= row <= size and 0 <= col < size
    if direction == "v":
        return 0 <= row < size and 0 <= col <= size
    return False


def _adjacent_boxes(size, row, col, direction):
    """Boxes that share the given edge, as ``(box_row, box_col)`` pairs."""
    boxes = []
    if direction == "h":
        if row > 0:
            boxes.append((row - 1, col))
        if row < size:
            boxes.append((row, col))
    elif direction == "v":
        if col > 0:
            boxes.append((row, col - 1))
        if col < size:
            boxes.append((row, col))
    return boxes


def _box_edge_count(h, v, row, col):
    """How many of a box's four edges are drawn (non-zero)."""
    return ((1 if h[row][col] else 0) + (1 if h[row + 1][col] else 0)
            + (1 if v[row][col] else 0) + (1 if v[row][col + 1] else 0))


def _completed_by(h, v, size, row, col, direction):
    """Boxes that drawing the (currently undrawn) edge would complete."""
    done = []
    for br, bc in _adjacent_boxes(size, row, col, direction):
        if _box_edge_count(h, v, br, bc) == 3:
            done.append((br, bc))
    return done


def _grid_ok(raw, rows, cols):
    """Strict shape/value check for a private 0/1/2 matrix."""
    if not isinstance(raw, list) or len(raw) != rows:
        return False
    for line in raw:
        if not isinstance(line, list) or len(line) != cols:
            return False
        for value in line:
            if type(value) is not int or value not in (0, 1, 2):
                return False
    return True


def _grid_or_none(raw, rows, cols):
    """Copy a 0/1/2 matrix, or return None when it is not a valid grid."""
    if not _grid_ok(raw, rows, cols):
        return None
    return [line[:] for line in raw]


def _safe_grid(raw, rows, cols):
    """Lenient copy for damaged saves: anything odd becomes 0 (undrawn/empty)."""
    grid = [[0] * cols for _ in range(rows)]
    if not isinstance(raw, list):
        return grid
    for r in range(min(rows, len(raw))):
        line = raw[r]
        if not isinstance(line, list):
            continue
        for c in range(min(cols, len(line))):
            value = line[c]
            if type(value) is int and value in (1, 2):
                grid[r][c] = value
    return grid


def _state_ok(data):
    """Strict structural validation used before mutating a round."""
    if not isinstance(data, dict):
        return False
    difficulty = normalize_difficulty(data.get("difficulty"))
    if difficulty is None:
        return False
    size = DIFFICULTIES[difficulty]["size"]
    h = data.get("h_edges")
    v = data.get("v_edges")
    owners = data.get("owners")
    if (not _grid_ok(h, size + 1, size) or not _grid_ok(v, size, size + 1)
            or not _grid_ok(owners, size, size)):
        return False
    for r in range(size):
        for c in range(size):
            count = _box_edge_count(h, v, r, c)
            owner = owners[r][c]
            if owner:
                if count != 4:
                    return False
            elif count == 4:
                return False
    if data.get("status") not in STATUSES:
        return False
    if data.get("next") not in SIDES:
        return False
    if not isinstance(data.get("moves"), list):
        return False
    return True


# ------------------------------------------------------------ bitboard search
# Edges are numbered row-major: first every horizontal edge (size+1 rows × size
# columns), then every vertical edge (size rows × size+1 columns).  A position
# in the search is a single ``drawn`` bit mask; that keeps the bounded
# alpha-beta opponent fast without touching the public matrices.

class _SearchAbort(Exception):
    """Raised when the node budget for one AI decision is exhausted."""


_INF = 10 ** 6


def _build_tables(size):
    horizontal = size * (size + 1)
    total = horizontal + size * (size + 1)
    box_masks = []
    for r in range(size):
        for c in range(size):
            mask = ((1 << (r * size + c))
                    | (1 << ((r + 1) * size + c))
                    | (1 << (horizontal + r * (size + 1) + c))
                    | (1 << (horizontal + r * (size + 1) + c + 1)))
            box_masks.append(mask)
    edge_boxes = []
    for e in range(total):
        edge_boxes.append(tuple(i for i, mask in enumerate(box_masks) if mask & (1 << e)))
    return ((1 << total) - 1, tuple(box_masks), tuple(edge_boxes), size, horizontal)


_TABLES = {3: _build_tables(3), 4: _build_tables(4)}


def _encode_edge(size, row, col, direction):
    if direction == "h":
        return row * size + col
    return size * (size + 1) + row * (size + 1) + col


def _decode_edge(size, index):
    horizontal = size * (size + 1)
    if index < horizontal:
        return index // size, index % size, "h"
    index -= horizontal
    return index // (size + 1), index % (size + 1), "v"


def _mask_from_matrices(size, h, v):
    mask = 0
    for r in range(size + 1):
        for c in range(size):
            if h[r][c]:
                mask |= 1 << (r * size + c)
    base = size * (size + 1)
    for r in range(size):
        for c in range(size + 1):
            if v[r][c]:
                mask |= 1 << (base + r * (size + 1) + c)
    return mask


def _classify(drawn, table):
    """Split legal edges into captures, safe edges and gifting edges."""
    full, masks, edge_boxes, _size, _horizontal = table
    caps, safe, other = [], [], []
    bits = full & ~drawn
    while bits:
        low = bits & -bits
        bits ^= low
        e = low.bit_length() - 1
        after = drawn | low
        gain = 0
        unsafe = False
        for bi in edge_boxes[e]:
            count = (after & masks[bi]).bit_count()
            if count == 4:
                gain += 1
            elif count == 3:
                unsafe = True
        if gain:
            caps.append((e, gain))
        elif unsafe:
            other.append(e)
        else:
            safe.append(e)
    return caps, safe, other


def _gift(drawn, e, table):
    """Number of three-sided boxes that drawing *e* would hand to the other side."""
    _full, masks, edge_boxes, _size, _horizontal = table
    after = drawn | (1 << e)
    return sum(1 for bi in edge_boxes[e] if (after & masks[bi]).bit_count() == 3)


def _quiet_key(drawn, e, table):
    """Heuristic tuple for a safe quiet move (higher is better)."""
    full, masks, edge_boxes, size, _horizontal = table
    after = drawn | (1 << e)
    counts = [(after & mask).bit_count() for mask in masks]
    traps = sum(1 for count in counts if count == 2)
    bits = full & ~after
    opp_safe = 0
    while bits:
        low = bits & -bits
        bits ^= low
        f = low.bit_length() - 1
        allowed = True
        for bi in edge_boxes[f]:
            if counts[bi] == 2:
                allowed = False
                break
        if allowed:
            opp_safe += 1
    row, col, direction = _decode_edge(size, e)
    if direction == "h":
        mx, my = 2 * col + 1, 2 * row
    else:
        mx, my = 2 * col, 2 * row + 1
    center = -(abs(mx - size) + abs(my - size))
    return (-opp_safe, traps, center)


def _greedy_diff(drawn, table):
    """Leaf evaluation: boxes the side to move can take in the forced chain.

    Both sides are assumed to take every available box (the same policy the
    search applies at every node).  The value is from the side's perspective.
    """
    full, masks, edge_boxes, _size, _horizontal = table
    diff = 0
    while True:
        bits = full & ~drawn
        if not bits:
            break
        best_edge = -1
        best_gain = 0
        while bits:
            low = bits & -bits
            bits ^= low
            e = low.bit_length() - 1
            after = drawn | low
            gain = 0
            for bi in edge_boxes[e]:
                if (after & masks[bi]) == masks[bi]:
                    gain += 1
            if gain > best_gain:
                best_gain, best_edge = gain, e
        if best_edge < 0:
            break
        drawn |= 1 << best_edge
        diff += best_gain
    return diff


# --------------------------------------------------------------- command parser
def parse_command(text):
    """Parse a web payload into ``("line", (row, col, dir))`` / ``("level", id)``.

    Accepted forms (dict or JSON string):

    * ``{"row": r, "col": c, "dir": "h"|"v"}`` — canonical line payload;
    * ``{"action": "line", "row": r, "col": c, "dir": "h"|"v"}`` — alias;
    * ``{"action": "level", "value": "classic"|"expert"}`` — switch level;
    * ``{"level": "classic"|"expert"}`` (and ``{"difficulty": ...}``) — alias.

    Booleans, floats, numeric strings, extra keys, unknown actions, broken or
    oversized JSON all return ``None``.  Bounds are checked against the current
    board by :meth:`DotsBoxesGame.advance`.
    """
    if isinstance(text, dict):
        payload = text
    elif isinstance(text, str):
        raw = text.strip()
        if not raw or len(raw) > 240:
            return None
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError):
            return None
    else:
        return None
    if not isinstance(payload, dict) or not payload or len(payload) > 8:
        return None
    keys = frozenset(payload)

    if keys == {"row", "col", "dir"} or keys == {"action", "row", "col", "dir"}:
        if "action" in payload and payload.get("action") != "line":
            return None
        row, col, direction = payload.get("row"), payload.get("col"), payload.get("dir")
        if type(row) is not int or type(col) is not int:
            return None
        if direction not in ("h", "v"):
            return None
        return ("line", (row, col, direction))

    if keys == {"action", "value"}:
        if payload.get("action") not in ("level", "difficulty"):
            return None
        value = payload.get("value")
    elif keys == {"level"}:
        value = payload.get("level")
    elif keys == {"difficulty"}:
        value = payload.get("difficulty")
    else:
        return None
    if not isinstance(value, str):
        # Unknown level names are reported by ``advance`` as an unknown level
        # (with the two valid choices); only the payload shape is checked here.
        return None
    return ("level", value)


def _event_view(raw):
    """Copy only the client-safe fields of a private event record."""
    if not isinstance(raw, dict):
        return None
    view = {}
    seq = raw.get("seq")
    if type(seq) is int and seq >= 0:
        view["seq"] = seq
    kind = raw.get("type")
    if isinstance(kind, str) and kind in _EVENT_TYPES:
        view["type"] = kind
    difficulty = normalize_difficulty(raw.get("difficulty"))
    if difficulty is not None:
        view["difficulty"] = difficulty
    size = raw.get("size")
    if type(size) is int and size in (3, 4):
        view["size"] = size
    for key in ("seat", "player", "row", "col", "scored"):
        value = raw.get(key)
        if type(value) is int and value >= 0:
            view[key] = value
    if raw.get("dir") in ("h", "v"):
        view["dir"] = raw["dir"]
    boxes = raw.get("boxes")
    if isinstance(boxes, list):
        clean = []
        for item in boxes[:4]:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                r, c = item
                if type(r) is int and type(c) is int and r >= 0 and c >= 0:
                    clean.append([r, c])
        view["boxes"] = clean
    if "bonus" in raw:
        view["bonus"] = bool(raw["bonus"])
    outcome = raw.get("outcome")
    if outcome in RESULT_OUTCOMES or outcome == "":
        view["outcome"] = outcome
    return view or None


def _move_view(raw, size):
    """Copy one recorded line move, rejecting malformed entries."""
    if not isinstance(raw, dict):
        return None
    row, col, direction = raw.get("row"), raw.get("col"), raw.get("dir")
    if not _edge_in_bounds(size, row, col, direction):
        return None
    player = raw.get("player")
    if player not in (1, 2):
        return None
    boxes = []
    raw_boxes = raw.get("boxes")
    if isinstance(raw_boxes, list):
        for item in raw_boxes:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                br, bc = item
                if type(br) is int and type(bc) is int and 0 <= br < size and 0 <= bc < size:
                    boxes.append([br, bc])
    move = {
        "player": player,
        "seat": 0 if player == 1 else 1,
        "row": row,
        "col": col,
        "dir": direction,
        "boxes": boxes,
        "scored": len(boxes),
        "bonus": bool(boxes),
    }
    seq = raw.get("seq")
    if type(seq) is int and seq >= 0:
        move["seq"] = seq
    outcome = raw.get("outcome")
    if outcome in RESULT_OUTCOMES:
        move["outcome"] = outcome
    return move


# ===========================================================================
class DotsBoxesGame(Game):
    name = "点格棋"
    short_name = "点格棋"
    aliases = {
        "dots_boxes", "dots-boxes", "dot boxes", "dots and boxes", "dots boxes",
        "dotsboxes", "dots & boxes", "点格棋", "围格棋", "画线围格",
    }
    description = ("你执金线先手，我执墨绿线后手。在相邻两点之间画一条线，"
                   "围成一个方框就得分并继续走；全部围完，方框多的一方获胜。")
    icon = "格"
    category = BOARD_GAMES
    duration = "3–8 分钟"
    web_script = "games/dots-boxes.js"
    companion_speech = True
    player_roles = {"human": "用户玩家执金线，先手", "ai": "你，AI伙伴执墨绿线，后手"}
    quick_messages = (
        ("这步怎么样？", "你觉得我刚才这一步怎么样？"),
        ("怎么破你？", "你刚才那步有什么打算？我想听听思路，先别替我画线。"),
        ("别放水哦", "认真一点，别故意让我，我想好好和你围几格。"),
    )

    AI_DELAY = AI_DELAY
    SEARCH_DEPTH = SEARCH_DEPTH
    NODE_LIMIT = NODE_LIMIT

    # ------------------------------------------------------------------- pvp
    @staticmethod
    def _is_pvp(data):
        return isinstance(data, dict) and bool(data.get("pvp"))

    # -------------------------------------------------------------- lifecycle
    @staticmethod
    def _config_difficulty(config):
        if isinstance(config, dict):
            for key in ("dots_boxes_difficulty", "dots_boxes_level", "difficulty", "level"):
                target = normalize_difficulty(config.get(key))
                if target is not None:
                    return target
        return DEFAULT_DIFFICULTY

    def _fresh_state(self, difficulty=DEFAULT_DIFFICULTY, *, event_seq=0,
                     pvp=False, seat_names=None):
        key = normalize_difficulty(difficulty) or DEFAULT_DIFFICULTY
        size = DIFFICULTIES[key]["size"]
        h = [[0] * size for _ in range(size + 1)]
        v = [[0] * (size + 1) for _ in range(size)]
        owners = [[0] * size for _ in range(size)]
        base = event_seq if type(event_seq) is int and event_seq >= 0 else 0
        data = {
            "difficulty": key,
            "size": size,
            "h_edges": h,
            "v_edges": v,
            "owners": owners,
            "boxes": [{"row": r, "col": c, "owner": 0}
                      for r in range(size) for c in range(size)],
            "scores": {"human": 0, "ai": 0},
            "seat_scores": [0, 0],
            "next": "human",
            "status": "ready",
            "moves": [],
            "last_move": None,
            "event_seq": base,
            "last_event": {"seq": base, "type": "start", "difficulty": key, "size": size},
        }
        if pvp:
            data["pvp"] = True
            names = _clean_seat_names(seat_names)
            if any(names):
                data["seat_names"] = names
        return data

    def start(self, config, rng):
        """Deal a fresh round in ``ready`` (classic unless configured otherwise)."""
        difficulty = self._config_difficulty(config)
        pvp = isinstance(config, dict) and config.get("pvp") is True
        names = _clean_seat_names(config.get("seat_names")) if isinstance(config, dict) else []
        return self._fresh_state(difficulty, pvp=pvp, seat_names=names if pvp else None)

    def restart(self, config, rng, previous_view):
        """Fresh round: keep a valid previous level and any PvP seat identity."""
        data = self.start(config, rng)
        previous = previous_view if isinstance(previous_view, dict) else {}
        previous_difficulty = normalize_difficulty(previous.get("difficulty"))
        if previous_difficulty is not None and previous_difficulty != data["difficulty"]:
            data = self._fresh_state(
                previous_difficulty, pvp=bool(data.get("pvp")),
                seat_names=data.get("seat_names"),
            )
        if previous.get("pvp") is True:
            data["pvp"] = True
            names = _clean_seat_names(previous.get("seat_names"))
            if any(names):
                data["seat_names"] = names
        return data

    def controls(self, data):
        if self._is_pvp(data):
            return {"type": "custom", "again_label": "再来一局", "concede_label": "认输"}
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    # ------------------------------------------------------------- copy text
    def opening(self, data):
        difficulty = normalize_difficulty(data.get("difficulty")) or DEFAULT_DIFFICULTY
        spec = DIFFICULTIES[difficulty]
        size = spec["size"]
        rules = ("双方轮流在相邻两点之间画一条未画的线；谁画下最后一条边、围成一个方框，"
                 "就立刻得到这个方框的 1 分并继续走，没有围成方框就换手。"
                 f"全部 {size * size} 个方框都有主后，分数高的一方获胜，同分就是和棋。")
        switch = ("首条线落下前可以随时用难度胶囊换档，第一条线落下后难度锁定。")
        if self._is_pvp(data):
            first, second = _seat_names(data)
            return Turn(
                f"双人点格棋开始：{first} 执金线先手，{second} 执墨绿线后手。"
                f"本局是「{spec['name']}」：{size}×{size} 个方框、{size + 1}×{size + 1} 个点、"
                f"{spec['edges']} 条边。{rules}{switch}由 {first} 先画第一条线。",
                generated=True,
            )
        return Turn(
            "来下点格棋吧！你执金线先手，我执墨绿线后手。"
            f"本局是「{spec['name']}」：{size}×{size} 个方框、{size + 1}×{size + 1} 个点、"
            f"{spec['edges']} 条边。{rules}{switch}点任意一条边，或者在难度胶囊里换一档再开始。"
        )

    def instructions(self, data):
        difficulty = normalize_difficulty(data.get("difficulty")) or DEFAULT_DIFFICULTY
        spec = DIFFICULTIES[difficulty]
        size = spec["size"]
        protocol = ("点阵行列从 1 开始；接口里 r、c 从 0 开始：h 边是 (r,c)→(r,c+1)，"
                    "v 边是 (r,c)→(r+1,c)，提交 {\"row\":r,\"col\":c,\"dir\":\"h|v\"}；"
                    "首条线落下前可提交 {\"action\":\"level\",\"value\":\"classic|expert\"} 换难度。")
        core = (f"「{spec['name']}」：{size}×{size} 个方框、{size + 1}×{size + 1} 个点、{spec['edges']} 条边。"
                "双方轮流画一条未画的线；完成 1 个或多个方框立即得到相应分数并继续走，"
                "没有完成方框就换手。全部方框归属后分数高者胜，同分平局（和棋）。")
        if self._is_pvp(data):
            first, second = _seat_names(data)
            return (f"双人点格棋 {core}{first} 执金线（席 0，先手），{second} 执墨绿线（席 1，后手）。"
                    f"{protocol}首条线落下后难度锁定。")
        return (f"点格棋 {core}你执金线先手，伙伴执墨绿线后手。{protocol}"
                "首条线落下后难度锁定；伙伴会自动应手，等待期间仍可聊天。")

    # ------------------------------------------------------------------ pvp
    def _turn_text(self, data, side):
        """Who moves next, phrased for solo or the neutral PvP table."""
        if self._is_pvp(data):
            return _seat_names(data)[1 if side == "ai" else 0]
        return "你" if side == "human" else "伙伴"

    def _score_line(self, data, scores=None):
        scores = scores or data.get("scores") or {"human": 0, "ai": 0}
        human, ai = scores.get("human", 0), scores.get("ai", 0)
        if self._is_pvp(data):
            first, second = _seat_names(data)
            return f"现在 {first} {human} : {ai} {second}。"
        return f"现在 你 {human} : {ai} 伙伴。"

    def _finish_text(self, data, outcome):
        size = data.get("size") if data.get("size") in (3, 4) else 3
        total = size * size
        scores = data.get("scores") or {"human": 0, "ai": 0}
        human, ai = scores.get("human", 0), scores.get("ai", 0)
        if self._is_pvp(data):
            first, second = _seat_names(data)
            if outcome == "user_won":
                return (f"全部 {total} 个方框都围好了：{first} {human} : {ai} {second}，"
                        f"{first} 拿下这局！点“再来一局”两位可以再战一盘。")
            if outcome == "bot_won":
                return (f"全部 {total} 个方框都围好了：{first} {human} : {ai} {second}，"
                        f"{second} 拿下这局！点“再来一局”两位可以再战一盘。")
            return (f"全部 {total} 个方框都围好了：{first} {human} : {ai} {second}，"
                    "双方打平，这局和棋。点“再来一局”两位可以再战一盘。")
        if outcome == "user_won":
            return (f"全部 {total} 个方框都围好了：你以 {human} : {ai} 赢下这局，漂亮！"
                    "点“再来一局”再来一盘。")
        if outcome == "bot_won":
            return (f"全部 {total} 个方框都围好了：我以 {ai} : {human} 拿下这局。"
                    "点“再来一局”再战一盘？")
        return (f"全部 {total} 个方框都围好了：双方 {human} : {ai} 打平，这局和棋。"
                "点“再来一局”再来一盘。")

    def _line_facts(self, data, move, finished, outcome):
        label = _edge_label(move["row"], move["col"], move["dir"])
        scored = move.get("scored", 0)
        score_line = self._score_line(data)
        if finished:
            if outcome == "user_won":
                feeling = "impressed"
            elif outcome == "bot_won":
                feeling = "smug" if not self._is_pvp(data) else "playful"
            else:
                feeling = "relaxed"
            return self._finish_text(data, outcome), feeling
        if self._is_pvp(data):
            names = _seat_names(data)
            seat = move.get("seat", 0)
            mover, other = names[seat], names[1 - seat]
            if scored:
                text = (f"{mover}在{label}画了一条线，围成 {scored} 个方框，再得 {scored} 分，"
                        f"继续走。{score_line}")
            else:
                text = f"{mover}在{label}画了一条线，轮到{other}。{score_line}"
            return text, "playful"
        if move.get("player") == 1:
            if scored:
                text = (f"你在{label}画了一条线，围成 {scored} 个方框，得到 {scored} 分，"
                        f"继续走！{score_line}")
            else:
                text = f"你在{label}画了一条线。轮到我想一想。{score_line}"
        else:
            if scored:
                text = (f"我在{label}画了一条线，围成 {scored} 个方框，再得 {scored} 分，"
                        f"继续走。{score_line}")
            else:
                text = f"我在{label}画了一条线。轮到你了。{score_line}"
        return text, "playful"

    # ------------------------------------------------------------------ public
    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe state; everything is copied."""
        source = data if isinstance(data, dict) else {}
        difficulty = normalize_difficulty(source.get("difficulty")) or DEFAULT_DIFFICULTY
        spec = DIFFICULTIES[difficulty]
        size = spec["size"]
        h = _safe_grid(source.get("h_edges", source.get("h")), size + 1, size)
        v = _safe_grid(source.get("v_edges", source.get("v")), size, size + 1)
        owners = _safe_grid(source.get("owners"), size, size)
        pvp = bool(source.get("pvp"))

        human = sum(1 for line in owners for value in line if value == 1)
        ai = sum(1 for line in owners for value in line if value == 2)
        claimed = human + ai
        total = size * size

        moves = []
        raw_moves = source.get("moves")
        if isinstance(raw_moves, list):
            for item in raw_moves[-100:]:
                move = _move_view(item, size)
                if move is not None:
                    moves.append(move)

        last_move = _move_view(source.get("last_move"), size)
        if last_move is None and moves:
            last_move = dict(moves[-1])

        raw_status = source.get("status")
        if raw_status in STATUSES:
            status = raw_status
        else:
            status = "playing" if moves else "ready"
        if status == "ready" and moves:
            status = "playing"
        if status in ("ready", "playing") and claimed == total:
            if human > ai:
                status = "user_won"
            elif ai > human:
                status = "bot_won"
            else:
                status = "draw"
        finished = status in TERMINAL
        outcome = status if finished else ""

        next_side = source.get("next") if source.get("next") in SIDES else "human"
        if finished:
            next_side = _next_for_outcome(status)
        elif status == "ready":
            next_side = "human"

        counts = {"human": human, "ai": ai}
        boxes = [{"row": r, "col": c, "owner": owners[r][c]}
                 for r in range(size) for c in range(size)]
        difficulties = [
            {
                "key": key,
                "name": DIFFICULTIES[key]["name"],
                "label": DIFFICULTIES[key]["label"],
                "size": DIFFICULTIES[key]["size"],
                "boxes": DIFFICULTIES[key]["boxes"],
                "edges": DIFFICULTIES[key]["edges"],
                "blurb": DIFFICULTIES[key]["blurb"],
            }
            for key in DIFFICULTY_ORDER
        ]
        if pvp:
            coordinates = ("点阵行、列都从 1 开始（从上到下、从左到右）；0=未画，"
                           "1=席 0（金线）已画，2=席 1（墨绿线）已画；owners 同理。"
                           "h 边 (r,c)→(r,c+1)，v 边 (r,c)→(r+1,c)，r、c 从 0 开始。")
        else:
            coordinates = ("点阵行、列都从 1 开始（从上到下、从左到右）；0=未画，"
                           "1=你（金线）已画，2=伙伴（墨绿线）已画；owners 同理。"
                           "h 边 (r,c)→(r,c+1)，v 边 (r,c)→(r+1,c)，r、c 从 0 开始。")
        view = {
            "size": size,
            "box_rows": size,
            "box_cols": size,
            "dot_rows": size + 1,
            "dot_cols": size + 1,
            "difficulty": difficulty,
            "difficulty_name": spec["name"],
            "difficulties": difficulties,
            "h": [line[:] for line in h],
            "v": [line[:] for line in v],
            "h_edges": [line[:] for line in h],
            "v_edges": [line[:] for line in v],
            "owners": [line[:] for line in owners],
            "boxes": boxes,
            "scores": counts,
            "box_total": total,
            "boxes_claimed": claimed,
            "boxes_left": total - claimed,
            "next": next_side,
            "turn": next_side,
            "move_count": len(moves),
            "status": status,
            "finished": finished,
            "outcome": outcome,
            "moves": moves,
            "last_move": last_move,
            "last_event": _event_view(source.get("last_event")),
            "rules": self.instructions(source),
            "coordinates": coordinates,
        }
        if pvp:
            view["pvp"] = True
            view["seat_names"] = _seat_names(source)
            view["seat_scores"] = [human, ai]
        return view

    # ------------------------------------------------------------------- moves
    def _next_seq(self, data):
        previous = data.get("event_seq")
        seq = previous + 1 if type(previous) is int and previous >= 0 else 1
        data["event_seq"] = seq
        return seq

    def _sync_private(self, data):
        """Keep derived private fields (scores, seat_scores, boxes) consistent."""
        size = data["size"]
        owners = data["owners"]
        human = sum(1 for line in owners for value in line if value == 1)
        ai = sum(1 for line in owners for value in line if value == 2)
        data["scores"] = {"human": human, "ai": ai}
        data["seat_scores"] = [human, ai]
        data["boxes"] = [{"row": r, "col": c, "owner": owners[r][c]}
                         for r in range(size) for c in range(size)]

    def _invalid_command_text(self):
        return ("这一步没看懂。画线请提交 {\"row\":r,\"col\":c,\"dir\":\"h|v\"}"
                "（r、c 从 0 开始，h 向右、v 向下）；换难度请提交 "
                "{\"action\":\"level\",\"value\":\"classic|expert\"}。这一步没有改动棋盘。")

    def _out_of_bounds_text(self, size):
        return (f"这条线超出点阵范围了：h 边 row 0–{size}、col 0–{size - 1}，"
                f"v 边 row 0–{size - 1}、col 0–{size}。这一步没有改动棋盘。")

    def _select_level(self, data, value):
        current = normalize_difficulty(data.get("difficulty")) or DEFAULT_DIFFICULTY
        target = normalize_difficulty(value)
        if target is None:
            return Turn("没有这一档难度，只能选「经典 3×3」或「挑战 4×4」。"
                        "这一步没有改动棋盘。", generated=True)
        status = data.get("status")
        moves = data.get("moves")
        locked = status != "ready" or (isinstance(moves, list) and len(moves) > 0)
        current_name = DIFFICULTIES[current]["name"]
        if locked:
            if status in TERMINAL:
                return Turn(
                    f"这一局已经结束，难度已锁定在「{current_name}」；点“再来一局”开始新一局，"
                    "新一局首条线落下前可以再换一档。这一步没有改动棋盘。",
                    generated=True,
                )
            return Turn(
                f"第一条线已经落下，难度锁定在「{current_name}」了；想换难度可以点“再来一局”"
                "重新开始。这一步没有改动棋盘。",
                generated=True,
            )
        if target == current:
            return Turn(
                f"当前已经是「{current_name}」难度，棋盘没有变化；首条线落下前可以随时换一档。",
                generated=True,
            )
        previous_seq = data.get("event_seq")
        base = previous_seq if type(previous_seq) is int and previous_seq >= 0 else 0
        fresh = self._fresh_state(target, event_seq=base)
        if self._is_pvp(data):
            fresh["pvp"] = True
            if "seat_names" in data:
                fresh["seat_names"] = copy.deepcopy(data["seat_names"])
        data.clear()
        data.update(fresh)
        seq = self._next_seq(data)
        spec = DIFFICULTIES[target]
        data["last_event"] = {"seq": seq, "type": "level", "difficulty": target,
                              "size": spec["size"]}
        return Turn(
            f"已切换到「{spec['name']}」：{spec['size']}×{spec['size']} 个方框、"
            f"{spec['size'] + 1}×{spec['size'] + 1} 个点、{spec['edges']} 条边，"
            "棋盘已经重新摆好。首条线落下后难度锁定。",
            "playful", generated=True,
        )

    def _apply_line(self, data, row, col, direction):
        """Apply one validated, undrawn edge for the side in ``data["next"]``."""
        size = data["size"]
        h = data["h_edges"]
        v = data["v_edges"]
        owners = data["owners"]
        side = data["next"]
        player = 1 if side == "human" else 2

        if direction == "h":
            h[row][col] = player
        else:
            v[row][col] = player

        new_boxes = []
        for br, bc in _adjacent_boxes(size, row, col, direction):
            if owners[br][bc] == 0 and _box_edge_count(h, v, br, bc) == 4:
                owners[br][bc] = player
                new_boxes.append([br, bc])
        scored = len(new_boxes)
        data["status"] = "playing"
        seq = self._next_seq(data)
        all_claimed = all(owners[r][c] != 0 for r in range(size) for c in range(size))

        outcome = ""
        if all_claimed:
            human = sum(1 for line in owners for value in line if value == 1)
            ai = sum(1 for line in owners for value in line if value == 2)
            outcome = "user_won" if human > ai else "bot_won" if ai > human else "draw"
            data["status"] = outcome
            data["next"] = _next_for_outcome(outcome)
        elif scored:
            data["next"] = side
        else:
            data["next"] = "ai" if side == "human" else "human"

        move = {
            "seq": seq,
            "player": player,
            "seat": 0 if player == 1 else 1,
            "row": row,
            "col": col,
            "dir": direction,
            "boxes": [list(box) for box in new_boxes],
            "scored": scored,
            "bonus": scored > 0,
        }
        if outcome:
            move["outcome"] = outcome
        data["moves"].append(move)
        data["last_move"] = copy.deepcopy(move)
        data["last_event"] = {
            "seq": seq, "type": "line", "seat": move["seat"], "player": player,
            "row": row, "col": col, "dir": direction,
            "boxes": [list(box) for box in new_boxes], "scored": scored,
            "bonus": scored > 0, "outcome": outcome,
        }
        self._sync_private(data)
        facts, feeling = self._line_facts(data, move, bool(outcome), outcome)
        return Turn(facts, feeling, bool(outcome), outcome, generated=True)

    def advance(self, data, text, rng):
        """Apply one line / level command for the side in ``data["next"]``."""
        if not isinstance(data, dict):
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        command = parse_command(text)
        if command is None:
            return Turn(self._invalid_command_text(), generated=True)
        kind, value = command
        if not _state_ok(data):
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        if kind == "level":
            return self._select_level(data, value)

        status = data.get("status")
        if status in TERMINAL:
            return Turn("这一局已经结束了，想继续可以点“再来一局”重新开始。"
                        "这一步没有改动棋盘。", "relaxed", generated=True)
        side = data.get("next")
        if side not in SIDES:
            return Turn("还没轮到可以画线的一方，稍等一下。这一步没有改动棋盘。", generated=True)
        if status == "ready" and side != "human":
            return Turn("首条线要由先手来画，请稍候。这一步没有改动棋盘。", generated=True)
        if not self._is_pvp(data) and side != "human":
            return Turn("等我走完这一手，就轮到你了。这一步没有改动棋盘。", generated=True)

        size = data["size"]
        row, col, direction = value
        if not _edge_in_bounds(size, row, col, direction):
            return Turn(self._out_of_bounds_text(size), generated=True)
        drawn = data["h_edges"][row][col] if direction == "h" else data["v_edges"][row][col]
        if drawn:
            return Turn("这个位置已经画过线了，换一条还没画的边吧。这一步没有改动棋盘。",
                        generated=True)
        return self._apply_line(data, row, col, direction)

    # ---------------------------------------------------------------------- AI
    def _board_of(self, data):
        """Return ``(size, h, v, difficulty)`` from a state or public view."""
        if not isinstance(data, dict):
            return None
        difficulty = normalize_difficulty(data.get("difficulty"))
        if difficulty is None:
            raw_size = data.get("size")
            if raw_size == 3:
                difficulty = "classic"
            elif raw_size == 4:
                difficulty = "expert"
        if difficulty is None:
            return None
        size = DIFFICULTIES[difficulty]["size"]
        h = _grid_or_none(data.get("h_edges", data.get("h")), size + 1, size)
        v = _grid_or_none(data.get("v_edges", data.get("v")), size, size + 1)
        if h is None or v is None:
            return None
        return size, h, v, difficulty

    def _choose(self, h, v, size, player, node_limit=None, max_depth=None):
        """Pick one legal move for rule side *player* (1 or 2)."""
        table = _TABLES[size]
        full = table[0]
        drawn = _mask_from_matrices(size, h, v)
        if not (full & ~drawn):
            return None
        limit = self.NODE_LIMIT if node_limit is None else max(1, int(node_limit))
        depth_cap = self.SEARCH_DEPTH if max_depth is None else max(1, int(max_depth))
        budget = {"nodes": 0, "limit": limit}
        caps, safe, other = _classify(drawn, table)
        if caps:
            candidates = sorted(caps, key=lambda item: (-item[1], item[0]))
            edge, gain = self._root_search(drawn, player, candidates, depth_cap, budget, table)
            mode = "capture"
        elif safe:
            best = None
            for e in safe:
                key = _quiet_key(drawn, e, table)
                item = (key, -e, e)
                if best is None or item > best[0]:
                    best = (item, e)
            edge, gain, mode = best[1], 0, "safe"
        else:
            candidates = [(e, 0) for e in sorted(other, key=lambda e: (_gift(drawn, e, table), e))]
            edge, gain = self._root_search(drawn, player, candidates, depth_cap, budget, table)
            mode = "sacrifice"
        row, col, direction = _decode_edge(size, edge)
        return {"row": row, "col": col, "dir": direction, "gain": gain,
                "nodes": budget["nodes"], "mode": mode}

    def choose_move(self, data, player=None, *, node_limit=None, max_depth=None):
        """Return the heuristic/search choice for *data* (private state or view).

        The result is ``{"row", "col", "dir", "gain", "nodes", "mode"}`` where
        ``mode`` is ``capture`` / ``safe`` / ``sacrifice``; ``None`` is returned
        for malformed data or a board without legal edges.  The input is never
        mutated and the choice is deterministic.
        """
        board = self._board_of(data)
        if board is None:
            return None
        size, h, v, _difficulty = board
        if player not in (1, 2):
            side = data.get("next") if isinstance(data, dict) else "human"
            player = 2 if side == "ai" else 1
        return self._choose(h, v, size, player, node_limit=node_limit, max_depth=max_depth)

    def _root_search(self, drawn, player, candidates, depth_cap, budget, table):
        """Iterative-deepening alpha-beta over a restricted root candidate list."""
        best_edge, best_gain = candidates[0]
        order = list(candidates)
        for depth in range(1, depth_cap + 1):
            alpha = -_INF
            local_best = None
            local_score = -_INF
            aborted = False
            try:
                for edge, gain in order:
                    after = drawn | (1 << edge)
                    if gain:
                        value = gain + self._negamax(
                            after, player, depth - 1, alpha - gain, _INF, budget, table)
                    else:
                        value = -self._negamax(
                            after, 3 - player, depth - 1, -_INF, -alpha, budget, table)
                    if value > local_score:
                        local_score, local_best = value, (edge, gain)
                    if value > alpha:
                        alpha = value
            except _SearchAbort:
                aborted = True
            if local_best is not None:
                best_edge, best_gain = local_best
                chosen = next(item for item in candidates if item[0] == best_edge)
                order = [chosen] + [item for item in order if item[0] != best_edge]
            if aborted:
                break
        return best_edge, best_gain

    def _negamax(self, drawn, player, depth, alpha, beta, budget, table):
        """Bounded negamax with extra-turn handling (captures keep the move)."""
        if budget["nodes"] >= budget["limit"]:
            raise _SearchAbort
        budget["nodes"] += 1
        full = table[0]
        if not (full & ~drawn):
            return 0
        if depth <= 0:
            return _greedy_diff(drawn, table)
        caps, safe, other = _classify(drawn, table)
        if caps:
            ordered = sorted(caps, key=lambda item: (-item[1], item[0]))
        elif safe:
            ordered = [(edge, 0) for edge in safe]
        else:
            ordered = [(edge, 0) for edge in sorted(
                other, key=lambda edge: (_gift(drawn, edge, table), edge))]
        best = -_INF
        for edge, gain in ordered:
            after = drawn | (1 << edge)
            if gain:
                value = gain + self._negamax(
                    after, player, depth - 1, alpha - gain, beta - gain, budget, table)
            else:
                value = -self._negamax(
                    after, 3 - player, depth - 1, -beta, -alpha, budget, table)
            if value > best:
                best = value
            if best > alpha:
                alpha = best
            if alpha >= beta:
                break
        return best

    def ai_delay(self, data):
        if not isinstance(data, dict) or self._is_pvp(data):
            return None
        if data.get("status") != "playing" or data.get("next") != "ai":
            return None
        return self.AI_DELAY

    async def ai_turn(self, data, rng, speak):
        """Play one local line for the companion; never asks a model."""
        if self._is_pvp(data):
            # PvP never schedules an AI job; stay harmless if anything calls us.
            return Turn("双人对战由两位玩家轮流画线，不需要自动代走。", generated=True)
        if not isinstance(data, dict):
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        status = data.get("status")
        if status in TERMINAL:
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。",
                        "relaxed", generated=True)
        if status == "ready":
            return Turn("现在还没有开始，先画下第一条线吧。", generated=True)
        if status != "playing":
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        if data.get("next") != "ai":
            return Turn("轮到你了，画一条线吧。", generated=True)
        if not _state_ok(data):
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        choice = await asyncio.to_thread(self.choose_move, data, 2)
        if choice is None:
            return Turn("棋盘上已经没有可以画的线了。", "relaxed", generated=True)
        return self._apply_line(data, choice["row"], choice["col"], choice["dir"])

    # --------------------------------------------------------------------- hint
    def hint(self, data):
        """Suggest a legal move for the side to move; never mutates the state."""
        if not isinstance(data, dict):
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        status = data.get("status") if data.get("status") in STATUSES else "ready"
        if status in TERMINAL:
            return Turn("这一局已经结束了，想继续可以点“再来一局”。",
                        "relaxed", generated=True)
        side = data.get("next") if data.get("next") in SIDES else "human"
        if not self._is_pvp(data) and side != "human":
            return Turn("等我走完这一手，再给你提示。", generated=True)
        if not _state_ok(data):
            return Turn("现在的棋盘暂时给不出可靠提示，可以点“再来一局”重新开始。",
                        "relaxed", generated=True)
        player = 1 if side == "human" else 2
        choice = self.choose_move(data, player, node_limit=min(self.NODE_LIMIT, 1200))
        if choice is None:
            return Turn("棋盘上已经没有可以画的线了。", "relaxed", generated=True)
        label = _edge_label(choice["row"], choice["col"], choice["dir"])
        if choice["gain"]:
            return Turn(f"提示：在{label}画线，可以立刻围成 {choice['gain']} 个方框并继续走。",
                        generated=True)
        if choice["mode"] == "safe":
            if status == "ready":
                return Turn(f"提示：先画{label}吧——开局这一步稳妥，不会马上送出方框；"
                            "首条线落下后难度锁定。", generated=True)
            return Turn(f"提示：可以看看{label}，画下它不会马上给对手送上方框。",
                        generated=True)
        return Turn(f"提示：目前已经没有完全安全的边了，可以看看{label}，尽量把损失压到最小。",
                    generated=True)

    # ------------------------------------------------------------------ concede
    def concede(self, data):
        """Solo: stop the round.  PvP: the side to move forfeits to the other."""
        if not isinstance(data, dict):
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        status = data.get("status")
        if self._is_pvp(data):
            if status in TERMINAL:
                return Turn("这一局已经结束了，不用再认输啦。",
                            "relaxed", True, status, generated=True)
            names = _seat_names(data)
            if data.get("next") == "ai":
                loser, winner, outcome = 1, 0, "user_won"
            else:
                loser, winner, outcome = 0, 1, "bot_won"
            data["status"] = outcome
            data["next"] = _next_for_outcome(outcome)
            data["last_event"] = {"seq": self._next_seq(data), "type": "concede",
                                  "seat": loser, "outcome": outcome}
            scores = data.get("scores") or {"human": 0, "ai": 0}
            human = sum(1 for line in data.get("owners", []) for value in line if value == 1)
            ai = sum(1 for line in data.get("owners", []) for value in line if value == 2)
            size = data.get("size") if data.get("size") in (3, 4) else 3
            total = size * size
            claimed = human + ai
            return Turn(
                f"{names[loser]}认输了，这局由{names[winner]}拿下。"
                f"已经围好 {claimed}/{total} 个方框，现在 {names[0]} {human} : {ai} {names[1]}。"
                "点“再来一局”可以重新开始。",
                "relaxed", True, outcome, generated=True,
            )
        if status in ("user_won", "bot_won", "draw"):
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。",
                        "relaxed", True, status, generated=True)
        if status == "stopped":
            return Turn("这一局已经收在这里了，点“再来一局”可以重新开始。",
                        "relaxed", True, "stopped", generated=True)
        moves = data.get("moves") if isinstance(data.get("moves"), list) else []
        data["status"] = "stopped"
        data["next"] = "human"
        data["last_event"] = {"seq": self._next_seq(data), "type": "stopped"}
        tail = (f"已经画了 {len(moves)} 条线。想再玩时点“再来一局”，我们重新摆一盘。"
                if moves else "还没画线呢。想玩时点“再来一局”就好。")
        return Turn("好，那这一局就先收在这里。" + tail, "relaxed", True, "stopped",
                    generated=True)

    # ---------------------------------------------------------------- describe
    def describe_action(self, data, text):
        command = parse_command(text)
        if command is None:
            return "尝试画线（这一步的输入无法识别）"
        kind, value = command
        if kind == "level":
            target = normalize_difficulty(value)
            if target is None:
                return "尝试切换难度（无效的档位）"
            return f"把难度切换到「{DIFFICULTIES[target]['name']}」"
        row, col, direction = value
        pvp = self._is_pvp(data)
        difficulty = normalize_difficulty(data.get("difficulty")) if isinstance(data, dict) else None
        size = DIFFICULTIES[difficulty or DEFAULT_DIFFICULTY]["size"]
        label = _edge_label(row, col, direction)
        if not _edge_in_bounds(size, row, col, direction):
            return f"{'尝试在点阵范围外画线' if not pvp else '尝试在点阵范围外画线'}"
        if pvp:
            seat = 1 if data.get("next") == "ai" else 0
            name = _seat_names(data)[seat]
            return f"{name}（{'金线' if seat == 0 else '墨绿线'}）在{label}画线"
        return f"你想在{label}画线"

    # -------------------------------------------------------------------- scene
    def scene_details(self, view):
        """Committed facts about the board for chat and the shared scene bridge."""
        if not isinstance(view, dict) or not view:
            return None
        difficulty = normalize_difficulty(view.get("difficulty"))
        if difficulty is None:
            raw_size = view.get("size")
            difficulty = "expert" if raw_size == 4 else "classic"
        spec = DIFFICULTIES[difficulty]
        size = spec["size"]
        status = view.get("status")
        if status not in STATUSES:
            status = "playing" if view.get("move_count") else "ready"
        finished = status in TERMINAL
        outcome = status if finished else ""
        next_side = view.get("next") if view.get("next") in SIDES else "human"
        if finished:
            next_side = _next_for_outcome(status)

        owners = _safe_grid(view.get("owners"), size, size)
        human = sum(1 for line in owners for value in line if value == 1)
        ai = sum(1 for line in owners for value in line if value == 2)
        raw_scores = view.get("scores")
        if isinstance(raw_scores, dict):
            candidate_h, candidate_a = raw_scores.get("human"), raw_scores.get("ai")
            if type(candidate_h) is int and type(candidate_a) is int and candidate_h >= 0 and candidate_a >= 0:
                human, ai = candidate_h, candidate_a
        claimed = human + ai
        total = view.get("box_total") if view.get("box_total") == size * size else size * size
        move_count = view.get("move_count")
        if type(move_count) is not int or move_count < 0:
            raw_moves = view.get("moves")
            move_count = len(raw_moves) if isinstance(raw_moves, list) else 0

        def actor_of(move):
            return "ai" if move.get("player") == 2 else "human"

        recent = []
        raw_moves = view.get("moves")
        if isinstance(raw_moves, list):
            valid_moves = [m for m in (_move_view(item, size) for item in raw_moves) if m]
            for move in valid_moves[-6:]:
                actor = actor_of(move)
                recent.append({
                    "actor": actor,
                    "seat": move["seat"],
                    "row": move["row"],
                    "col": move["col"],
                    "dir": move["dir"],
                    "scored": move["scored"],
                    "label": _edge_label(move["row"], move["col"], move["dir"]),
                })
        last = None
        raw_last = view.get("last_move")
        if isinstance(raw_last, dict):
            move = _move_view(raw_last, size)
            if move is not None:
                last = {
                    "actor": actor_of(move),
                    "seat": move["seat"],
                    "row": move["row"],
                    "col": move["col"],
                    "dir": move["dir"],
                    "scored": move["scored"],
                    "label": _edge_label(move["row"], move["col"], move["dir"]),
                }
        if last is None and recent:
            last = dict(recent[-1])

        pvp = bool(view.get("pvp"))
        if pvp:
            first, second = _seat_names(view)
            if status == "user_won":
                summary = (f"点格棋（{spec['name']}）：共 {move_count} 条线，"
                           f"{first}（金线）以 {human} : {ai} 赢下这局。")
            elif status == "bot_won":
                summary = (f"点格棋（{spec['name']}）：共 {move_count} 条线，"
                           f"{second}（墨绿线）以 {ai} : {human} 赢下这局。")
            elif status == "draw":
                summary = (f"点格棋（{spec['name']}）：共 {move_count} 条线，"
                           f"双方 {human} : {ai}，和棋。")
            elif status == "stopped":
                summary = (f"点格棋（{spec['name']}）：共 {move_count} 条线，"
                           "这局已收起，未分胜负。")
            elif status == "ready":
                summary = (f"点格棋（{spec['name']}）：{size}×{size} 方框，还没画线，"
                           f"等待 {first} 先手。")
            else:
                turn_name = first if next_side == "human" else second
                summary = (f"点格棋（{spec['name']}）：共 {move_count} 条线，"
                           f"轮到{turn_name}画线，当前 {first} {human} : {ai} {second}，"
                           f"已围好 {claimed}/{total} 个方框。")
        else:
            if status == "user_won":
                summary = (f"点格棋（{spec['name']}）：共 {move_count} 条线，"
                           f"用户（金线）以 {human} : {ai} 赢下这局。")
            elif status == "bot_won":
                summary = (f"点格棋（{spec['name']}）：共 {move_count} 条线，"
                           f"AI伙伴（墨绿线）以 {ai} : {human} 赢下这局。")
            elif status == "draw":
                summary = (f"点格棋（{spec['name']}）：共 {move_count} 条线，"
                           f"双方 {human} : {ai}，和棋。")
            elif status == "stopped":
                summary = (f"点格棋（{spec['name']}）：共 {move_count} 条线，"
                           "用户结束了这局，未分胜负。")
            elif status == "ready":
                summary = (f"点格棋（{spec['name']}）：{size}×{size} 方框，还没画线，"
                           "等待用户先选难度并画下第一条线。")
            else:
                turn_text = "用户" if next_side == "human" else "AI伙伴"
                summary = (f"点格棋（{spec['name']}）：共 {move_count} 条线，"
                           f"轮到{turn_text}画线，当前 用户 {human} : {ai} AI伙伴，"
                           f"已围好 {claimed}/{total} 个方框。")

        details = {
            "summary": summary,
            "move_count": move_count,
            "next": next_side,
            "status": status,
            "difficulty": difficulty,
            "box_total": total,
            "boxes_claimed": claimed,
            "scores": {"human": human, "ai": ai},
            "recent_moves": recent,
        }
        if last is not None:
            if pvp:
                names = _seat_names(view)
                actor_name = names[last["seat"]]
            else:
                actor_name = "AI伙伴" if last["actor"] == "ai" else "用户"
            details["last_move"] = last
            scored_text = f"，围成 {last['scored']} 个方框" if last.get("scored") else ""
            details["summary"] += f"最近一手：{actor_name}在{last['label']}画线{scored_text}。"
        if pvp:
            details["pvp"] = True
            details["seat_names"] = _seat_names(view)
            details["seat_scores"] = [human, ai]
        return details
