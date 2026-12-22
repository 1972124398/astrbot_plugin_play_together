"""Server-side rules for a seven-level, original Sokoban ("推箱子") challenge.

The browser only ever sees :meth:`SokobanGame.public`, an explicit allowlist of
board coordinates and counters.  Levels, the solver, the undo history and the
remaining future levels never cross that boundary.

Moves are tiny JSON payloads (or plain strings), checked against a strict
whitelist::

    "up" / "down" / "left" / "right"       (also w/a/s/d, arrow aliases)
    {"direction": "up"}
    {"action": "up"}                        (direction alias in the action slot)
    {"action": "undo"}                      # take back the last successful step
    {"action": "reset"}                     # replay the current level from scratch
    {"action": "next"}                      # only after the level is cleared

Clearing a non-final level reports ``level_complete`` and waits for an explicit
``next``; clearing the final level finishes the round with ``puzzle_win``.
Running out of patience is handled by :meth:`concede` (``stopped``).  Every
invalid payload is ignored without touching rule state or consuming randomness
(the game never uses any).  Undo history is bounded and the hint uses a
push-optimal A* solver, exposing only the single next step (never the solution).
"""

import heapq
import itertools
import json
from collections import deque

from .game_api import PUZZLE_GAMES, Game, Turn

DIRECTIONS = ("up", "left", "down", "right")
DIRECTION_LABELS = {"up": "上", "left": "左", "down": "下", "right": "右"}
DIRECTION_ARROWS = {"up": "↑", "left": "←", "down": "↓", "right": "→"}
DELTAS = {"up": (-1, 0), "left": (0, -1), "down": (1, 0), "right": (0, 1)}

#: alias -> canonical direction.  ASCII is matched case-insensitively.
_DIRECTION_ALIASES = {
    "up": "up", "u": "up", "w": "up", "arrowup": "up", "↑": "up", "上": "up",
    "down": "down", "d": "down", "s": "down", "arrowdown": "down", "↓": "down", "下": "down",
    "left": "left", "l": "left", "a": "left", "arrowleft": "left", "←": "left", "左": "left",
    "right": "right", "r": "right", "d": "right", "arrowright": "right", "→": "right", "右": "right",
}
# "d" is ambiguous between WASD (right) and a lone "down" alias, so WASD wins
# for "d" and the full word "down" is required for downward movement.
_DIRECTION_ALIASES["d"] = "right"
_ACTION_ALIASES = {
    "undo": "undo", "撤销": "undo", "撤回": "undo",
    "reset": "reset", "重置": "reset", "重开": "reset",
    "next": "next", "下一关": "next", "下一關": "next",
}

ACTION_NAMES = ("undo", "reset", "next")
STATUSES = ("playing", "level_complete", "won", "stopped")
EVENT_TYPES = ("start", "move", "push", "blocked", "undo", "reset", "next", "level_clear", "win", "stopped")
BLOCK_REASONS = ("wall", "box")
MAX_HISTORY = 100
MAX_PAYLOAD = 240
MAX_HINT_STATES = 40000
KEY_DIRECTIONS = {"ArrowUp": "up", "ArrowDown": "down", "ArrowLeft": "left", "ArrowRight": "right"}

# ---------------------------------------------------------------------------
# Hand-crafted, original levels.  `#` wall, `-`/space floor, `.` target,
# `$` box, `*` box on target, `@` player, `+` player on target.  Every map is
# enclosed by walls and every box count matches the target count.  All seven
# were checked with an independent solver (see tests/test_sokoban.py); the
# shortest push counts are 1, 2, 3, 5, 8, 10 and 15.
# ---------------------------------------------------------------------------
LEVEL_NAMES = (
    "第一关 · 初来仓库",
    "第二关 · 一上一下",
    "第三关 · 绕过隔墙",
    "第四关 · 四箱小阵",
    "第五关 · 转角木箱",
    "第六关 · 穿过长廊",
    "第七关 · 最后一间",
)

LEVELS = (
    (
        "#######",
        "#-----#",
        "#--.--#",
        "#--$--#",
        "#--@--#",
        "#-----#",
        "#######",
    ),
    (
        "#######",
        "#--.--#",
        "#--$--#",
        "#--@--#",
        "#--$--#",
        "#--.--#",
        "#######",
    ),
    (
        "########",
        "#-.$---#",
        "#------#",
        "#---#--#",
        "#------#",
        "#--$-.-#",
        "#-@----#",
        "########",
    ),
    (
        "#########",
        "#-------#",
        "#-.$--.-#",
        "#----$--#",
        "#-@-#---#",
        "#-$-#-$-#",
        "#-.---.-#",
        "#-------#",
        "#########",
    ),
    (
        "########",
        "#------#",
        "#-.$-.-#",
        "#------#",
        "#-$----#",
        "#--$---#",
        "#-@---.#",
        "########",
    ),
    (
        "##########",
        "#--------#",
        "#.-$----.#",
        "#-----$--#",
        "#-######-#",
        "#--------#",
        "#-$------#",
        "#.---$--.#",
        "#---@----#",
        "##########",
    ),
    (
        "#########",
        "#-------#",
        "#-.$--.-#",
        "#----$--#",
        "#-##@##-#",
        "#-$---$-#",
        "#-.---.-#",
        "#-------#",
        "#########",
    ),
)

TOTAL_LEVELS = len(LEVELS)

PUBLIC_KEYS = frozenset((
    "rows", "cols", "level", "total_levels", "level_name",
    "walls", "floor", "targets", "boxes", "player",
    "moves", "pushes", "total_moves", "total_pushes",
    "undo_available", "level_complete", "status", "goal_count", "boxes_on_goal",
    "levels_cleared", "hint", "last_move",
))


# ---------------------------------------------------------------------------
# Level parsing / static validation
# ---------------------------------------------------------------------------
def parse_level(rows):
    """Parse one textual level into a JSON-friendly static description.

    Raises ``ValueError`` for non-rectangular maps, unknown glyphs, a missing or
    duplicated player, mismatched boxes/targets, or an unsealed border.
    """
    rows = tuple(rows)
    if not rows or any(not isinstance(row, str) or not row for row in rows):
        raise ValueError("Sokoban level must have non-empty rows")
    width = len(rows[0])
    if any(len(row) != width for row in rows):
        raise ValueError("Sokoban level rows must have equal length")
    walls, targets, boxes = set(), set(), set()
    player = None
    for r, line in enumerate(rows):
        for c, ch in enumerate(line):
            cell = (r, c)
            if ch == "#":
                walls.add(cell)
            elif ch in ("-", " "):
                pass
            elif ch == ".":
                targets.add(cell)
            elif ch == "$":
                boxes.add(cell)
            elif ch == "*":
                boxes.add(cell)
                targets.add(cell)
            elif ch == "@":
                if player is not None:
                    raise ValueError("Sokoban level needs exactly one player")
                player = cell
            elif ch == "+":
                if player is not None:
                    raise ValueError("Sokoban level needs exactly one player")
                player = cell
                targets.add(cell)
            else:
                raise ValueError(f"Unknown Sokoban glyph: {ch!r}")
    if player is None:
        raise ValueError("Sokoban level needs a player")
    if not boxes or len(boxes) != len(targets):
        raise ValueError("Sokoban level needs as many boxes as targets")
    rows_count = len(rows)
    for r in range(rows_count):
        if rows[r][0] != "#" or rows[r][-1] != "#":
            raise ValueError("Sokoban level border must be walls")
    for c in range(width):
        if rows[0][c] != "#" or rows[-1][c] != "#":
            raise ValueError("Sokoban level border must be walls")
    floor = tuple(sorted((r, c) for r in range(rows_count) for c in range(width)
                         if (r, c) not in walls))
    return {
        "rows": rows_count,
        "cols": width,
        "walls": tuple(sorted(walls)),
        "floor": floor,
        "targets": tuple(sorted(targets)),
        "boxes": tuple(sorted(boxes)),
        "player": player,
    }


def _build_levels():
    specs = []
    for index, rows in enumerate(LEVELS):
        spec = parse_level(rows)
        spec["name"] = LEVEL_NAMES[index]
        specs.append(spec)
    return tuple(specs)


_LEVEL_SPECS = _build_levels()


def _cells_to_lists(cells):
    return [[r, c] for r, c in cells]


def _is_cell(value, rows, cols):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and type(value[0]) is int and type(value[1]) is int
            and 0 <= value[0] < rows and 0 <= value[1] < cols)


# ---------------------------------------------------------------------------
# Input parsing (strict allowlist, never raises)
# ---------------------------------------------------------------------------
def _normalize_direction(value):
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or len(raw) > 24:
        return None
    return _DIRECTION_ALIASES.get(raw.casefold())


def _normalize_action(value):
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or len(raw) > 24:
        return None
    return _ACTION_ALIASES.get(raw.casefold())


def parse_move(text):
    """Return ``("direction", name)`` / ``("action", name)`` or ``None``.

    Plain strings may be a direction alias (``up``, ``w``, ``arrowup``, ``↑``)
    or an action (``undo`` / ``reset`` / ``next``).  JSON strings or already
    decoded dicts must carry exactly one of ``direction`` or ``action``:

    * ``{"direction": "up"}``  – a direction alias;
    * ``{"action": "up"}``     – the same alias in the action slot;
    * ``{"action": "undo" | "reset" | "next"}``.

    Anything else (bad JSON, extra keys, non-string values, numbers, lists,
    unknown words, oversized payloads) is rejected without raising.
    """
    if isinstance(text, dict):
        payload = text
    elif isinstance(text, str):
        raw = text.strip()
        if not raw or len(raw) > MAX_PAYLOAD:
            return None
        if raw[0] in "{[":
            try:
                payload = json.loads(raw)
            except (ValueError, RecursionError):
                return None
            if not isinstance(payload, dict):
                return None
        else:
            if len(raw) <= 24:
                direction = _DIRECTION_ALIASES.get(raw.casefold())
                if direction is not None:
                    return "direction", direction
                action = _ACTION_ALIASES.get(raw.casefold())
                if action is not None:
                    return "action", action
            return None
    else:
        return None

    if len(payload) != 1:
        return None
    if "direction" in payload:
        direction = _normalize_direction(payload["direction"])
        return ("direction", direction) if direction is not None else None
    if "action" in payload:
        value = payload["action"]
        action = _normalize_action(value)
        if action is not None:
            return "action", action
        direction = _normalize_direction(value)
        return ("direction", direction) if direction is not None else None
    return None


# ---------------------------------------------------------------------------
# Push-optimal solver used by the hint (only the first step is ever revealed)
# ---------------------------------------------------------------------------
class _HintSolver:
    """A* over normalized push states with sound deadlock pruning.

    The heuristic is a minimum-cost assignment of boxes to targets using
    reverse-push distances computed on a walls-only board, which never
    overestimates the remaining pushes.  ``dead`` only rejects configurations
    that provably cannot be solved (a box that can never reach any target, or
    a filled 2x2 block containing a box off target).  A goal is reported only
    after it is popped, so the returned push count is optimal.  The search is
    bounded; ``"limit"`` means "unknown", never "unsolvable".
    """

    def __init__(self, rows, cols, walls, targets):
        self.rows = rows
        self.cols = cols
        self.walls = frozenset(walls)
        self.targets = frozenset(targets)
        self._nbrs = {}
        for cell in range(rows * cols):
            if cell in self.walls:
                continue
            r, c = divmod(cell, cols)
            out = []
            for name in DIRECTIONS:
                dr, dc = DELTAS[name]
                nr, nc = r + dr, c + dc
                if 0 <= nr < rows and 0 <= nc < cols and nr * cols + nc not in self.walls:
                    out.append((name, nr * cols + nc))
            self._nbrs[cell] = tuple(out)
        self._push_tables = tuple(self._reverse_push_table(t) for t in sorted(self.targets))

    def _reverse_push_table(self, target):
        dist = {target: 0}
        queue = deque([target])
        cols = self.cols
        while queue:
            cur = queue.popleft()
            cr, cc = divmod(cur, cols)
            for name in DIRECTIONS:
                dr, dc = DELTAS[name]
                pr, pc = cr - dr, cc - dc          # where the box stood before
                br, bc = cr - 2 * dr, cc - 2 * dc  # where the player had to stand
                if not (0 <= pr < self.rows and 0 <= pc < cols
                        and 0 <= br < self.rows and 0 <= bc < cols):
                    continue
                prev_cell, behind = pr * cols + pc, br * cols + bc
                if prev_cell in self.walls or behind in self.walls or prev_cell in dist:
                    continue
                dist[prev_cell] = dist[cur] + 1
                queue.append(prev_cell)
        return dist

    def _nearest(self, cell):
        best = None
        for table in self._push_tables:
            value = table.get(cell)
            if value is not None and (best is None or value < best):
                best = value
        return best

    def _matching(self, boxes):
        boxes = sorted(boxes)
        tables = self._push_tables
        best = 10 ** 9
        for perm in itertools.permutations(range(len(tables)), len(boxes)):
            total = 0
            for index, box in enumerate(boxes):
                total += tables[perm[index]].get(box, 999)
                if total >= best:
                    break
            if total < best:
                best = total
        return best

    def _dead(self, boxes):
        targets = self.targets
        for box in boxes:
            if box not in targets and self._nearest(box) is None:
                return True
        cols, walls = self.cols, self.walls
        for box in boxes:
            if box in targets:
                continue
            r, c = divmod(box, cols)
            for dr, dc in ((0, 0), (0, -1), (-1, 0), (-1, -1)):
                r0, c0 = r + dr, c + dc
                if r0 < 0 or c0 < 0 or r0 + 1 >= self.rows or c0 + 1 >= cols:
                    continue
                cells = (r0 * cols + c0, r0 * cols + c0 + 1,
                         (r0 + 1) * cols + c0, (r0 + 1) * cols + c0 + 1)
                if all(cell in walls or cell in boxes for cell in cells):
                    return True
        return False

    def _flood(self, start, blocked):
        """Return ``{cell: (distance, previous_cell, direction)}`` for the region."""
        seen = {start: (0, None, None)}
        queue = deque([start])
        nbrs = self._nbrs
        while queue:
            cur = queue.popleft()
            depth = seen[cur][0]
            for name, nxt in nbrs[cur]:
                if nxt in blocked or nxt in seen:
                    continue
                seen[nxt] = (depth + 1, cur, name)
                queue.append(nxt)
        return seen

    def _walk(self, reach, start, end):
        steps = []
        cur = end
        while cur != start:
            _, prev, name = reach[cur]
            steps.append(name)
            cur = prev
        steps.reverse()
        return steps

    def solve(self, boxes, player, max_expanded=MAX_HINT_STATES):
        """Return ``(outcome, pushes, steps)`` with outcome solved/unsolvable/limit."""
        cols = self.cols
        boxes = frozenset(boxes)
        targets = self.targets
        if boxes <= targets:
            return "solved", 0, []
        reach = self._flood(player, boxes)
        start = (boxes, min(reach))
        counter = 0
        best = {start: 0}
        parent = {}
        heap = [(self._matching(boxes), 0, counter, start)]
        expanded = 0
        while heap:
            _, cost, _, state = heapq.heappop(heap)
            if best.get(state, 10 ** 9) < cost:
                continue
            boxes_now, anchor = state
            if boxes_now <= targets:
                chain = []
                cur = state
                while cur != start:
                    prev_state, box, direction, behind = parent[cur]
                    chain.append((box, direction, behind))
                    cur = prev_state
                chain.reverse()
                steps = []
                current_boxes = boxes
                current_player = player
                for box, direction, behind in chain:
                    region = self._flood(current_player, current_boxes)
                    steps.extend(self._walk(region, current_player, behind))
                    steps.append(direction)
                    dr, dc = DELTAS[direction]
                    current_player = box
                    current_boxes = frozenset(
                        (current_boxes - {box}) | {box + dr * cols + dc})
                return "solved", len(chain), steps
            expanded += 1
            if expanded > max_expanded:
                return "limit", None, None
            region = self._flood(anchor, boxes_now)
            for box in sorted(boxes_now):
                br, bc = divmod(box, cols)
                for direction in DIRECTIONS:
                    dr, dc = DELTAS[direction]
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
                    if self._dead(next_boxes):
                        continue
                    next_state = (next_boxes, min(self._flood(box, next_boxes)))
                    next_cost = cost + 1
                    if next_cost >= best.get(next_state, 10 ** 9):
                        continue
                    best[next_state] = next_cost
                    parent[next_state] = (state, box, direction, behind)
                    counter += 1
                    heapq.heappush(heap, (next_cost + self._matching(next_boxes),
                                          next_cost, counter, next_state))
        return "unsolvable", None, None


# ---------------------------------------------------------------------------
# Small helpers for state / events
# ---------------------------------------------------------------------------
def _now_seq(data):
    seq = data.get("event_seq", 0)
    seq = seq + 1 if type(seq) is int and seq >= 0 else 1
    data["event_seq"] = seq
    return seq


def _event_view(event):
    """Copy only allowlisted fields of the last action event (safe to publish)."""
    if not isinstance(event, dict):
        return {"seq": 0, "type": "start"}
    view = {
        "seq": event["seq"] if type(event.get("seq")) is int and event["seq"] >= 0 else 0,
        "type": event["type"] if event.get("type") in EVENT_TYPES else "start",
    }
    if event.get("direction") in DIRECTIONS:
        view["direction"] = event["direction"]
    if type(event.get("pushed")) is bool:
        view["pushed"] = event["pushed"]
    if event.get("reason") in BLOCK_REASONS:
        view["reason"] = event["reason"]
    for key in ("from", "to"):
        cell = event.get(key)
        if isinstance(cell, (list, tuple)) and len(cell) == 2 and all(type(v) is int for v in cell):
            view[key] = [cell[0], cell[1]]
    if type(event.get("level")) is int and 1 <= event["level"] <= TOTAL_LEVELS:
        view["level"] = event["level"]
    return view


def _hint_view(hint):
    if isinstance(hint, dict) and hint.get("direction") in DIRECTIONS and hint.get("kind") in ("move", "push"):
        return {"direction": hint["direction"], "kind": hint["kind"]}
    return None


def _direction_phrase(direction, pushed=None):
    label = DIRECTION_LABELS.get(direction, "")
    if pushed is True:
        return f"向{label}推了一步木箱"
    if pushed is False:
        return f"向{label}走了一步"
    return f"向{label}移动"


# ---------------------------------------------------------------------------
# Game handler
# ---------------------------------------------------------------------------
class SokobanGame(Game):
    """Seven handcrafted Sokoban levels with undo, reset, next-level and hints."""

    name = "推箱子"
    short_name = "推箱子"
    aliases = ("sokoban", "推箱子", "仓库番", "推箱", "推箱子小游戏", "木箱仓库", "sokoban puzzle")
    description = "七间渐难的小仓库：绕开墙，把木箱推到花纹目标上，全部归位才算过关。"
    icon = "▣"
    category = PUZZLE_GAMES
    duration = "3–7 分钟"
    web_script = "games/sokoban.js"
    player_roles = {"human": "用户玩家，负责推箱子解谜", "ai": "你，AI伙伴，陪玩、给思路和鼓励"}
    quick_messages = (
        ("现在怎么走？", "帮我看看现在的推箱子局面：哪个箱子快到位了？给个简短思路，别直接替我走。"),
        ("卡住了", "我推箱子卡住了，可以只提示下一步往哪走吗？不要直接说整条解法。"),
        ("夸夸这步", "看看我刚才的推箱子操作，夸夸我的思路吧。"),
        ("休息一下", "推箱子有点烧脑，陪我聊两句放松一下吧。"),
    )

    # --------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        """Build a fresh run at level 1.  No randomness is used or consumed."""
        return self._level_state(0, total_moves=0, total_pushes=0, levels_cleared=0)

    def restart(self, config, rng, previous_view):
        """A new round always restarts from level 1; previous views are ignored."""
        return self.start(config, rng)

    @staticmethod
    def _level_state(index, *, total_moves=0, total_pushes=0, levels_cleared=0):
        spec = _LEVEL_SPECS[index]
        return {
            "level": index,
            "rows": spec["rows"],
            "cols": spec["cols"],
            "walls": _cells_to_lists(spec["walls"]),
            "floor": _cells_to_lists(spec["floor"]),
            "targets": _cells_to_lists(spec["targets"]),
            "boxes": _cells_to_lists(spec["boxes"]),
            "player": list(spec["player"]),
            "moves": 0,
            "pushes": 0,
            "total_moves": total_moves,
            "total_pushes": total_pushes,
            "history": [],
            "status": "playing",
            "levels_cleared": levels_cleared,
            "hint": None,
            "last_move": {"seq": 0, "type": "start", "level": index + 1},
            "event_seq": 0,
        }

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    # ------------------------------------------------------------------ public
    def public(self, data, viewer="human"):
        """Explicit allowlist of public state; never return the private dict."""
        level = data.get("level", 0)
        status = data.get("status", "playing")
        rows, cols = data.get("rows", 0), data.get("cols", 0)
        walls = data.get("walls") or []
        floor = data.get("floor") or []
        targets = data.get("targets") or []
        boxes = data.get("boxes") or []
        target_set = {tuple(cell) for cell in targets}
        boxes_on_goal = sum(1 for cell in boxes if tuple(cell) in target_set)
        goal_count = len(targets)
        level_complete = goal_count > 0 and boxes_on_goal >= goal_count
        history = data.get("history") or []
        moves = data.get("moves", 0)
        pushes = data.get("pushes", 0)
        return {
            "rows": rows,
            "cols": cols,
            "level": level + 1,
            "total_levels": TOTAL_LEVELS,
            "level_name": LEVEL_NAMES[level] if 0 <= level < TOTAL_LEVELS else "",
            "walls": [[cell[0], cell[1]] for cell in walls],
            "floor": [[cell[0], cell[1]] for cell in floor],
            "targets": [[cell[0], cell[1]] for cell in targets],
            "boxes": sorted([cell[0], cell[1]] for cell in boxes),
            "player": [data["player"][0], data["player"][1]],
            "moves": moves if type(moves) is int else 0,
            "pushes": pushes if type(pushes) is int else 0,
            "total_moves": data.get("total_moves", 0) if type(data.get("total_moves")) is int else 0,
            "total_pushes": data.get("total_pushes", 0) if type(data.get("total_pushes")) is int else 0,
            "undo_available": bool(history) and status == "playing",
            "level_complete": level_complete,
            "status": status,
            "goal_count": goal_count,
            "boxes_on_goal": boxes_on_goal,
            "levels_cleared": data.get("levels_cleared", 0) if type(data.get("levels_cleared")) is int else 0,
            "hint": _hint_view(data.get("hint")),
            "last_move": _event_view(data.get("last_move")),
        }

    # ---------------------------------------------------------------- validation
    @staticmethod
    def _data_ok(data):
        if not isinstance(data, dict):
            return False
        level = data.get("level")
        if type(level) is not int or not 0 <= level < TOTAL_LEVELS:
            return False
        if data.get("status") not in STATUSES:
            return False
        spec = _LEVEL_SPECS[level]
        rows, cols = spec["rows"], spec["cols"]
        if data.get("rows") != rows or data.get("cols") != cols:
            return False
        for key in ("walls", "floor", "targets", "boxes"):
            cells = data.get(key)
            if not isinstance(cells, list) or any(not _is_cell(cell, rows, cols) for cell in cells):
                return False
        if not _is_cell(data.get("player"), rows, cols):
            return False
        for key in ("moves", "pushes", "total_moves", "total_pushes"):
            value = data.get(key)
            if type(value) is not int or value < 0:
                return False
        for key in ("history", "last_move"):
            if not isinstance(data.get(key), (list, dict)):
                return False
        if data.get("hint") is not None and not isinstance(data.get("hint"), dict):
            return False
        return True

    @staticmethod
    def _box_set(data):
        return {tuple(cell) for cell in data["boxes"]}

    @staticmethod
    def _target_set(data):
        return {tuple(cell) for cell in data["targets"]}

    def _boxes_on_goal(self, data):
        targets = self._target_set(data)
        return sum(1 for cell in data["boxes"] if tuple(cell) in targets)

    def _goal_count(self, data):
        return len(data["targets"])

    def _progress_text(self, data):
        return (f"第 {data['level'] + 1}/{TOTAL_LEVELS} 关「{LEVEL_NAMES[data['level']].split(' · ', 1)[-1]}」"
                f"已有 {self._boxes_on_goal(data)}/{self._goal_count(data)} 个木箱就位，"
                f"本关 {data['moves']} 步、推箱 {data['pushes']} 次")

    def _set_blocked(self, data, direction, reason):
        """Record harmless bump feedback without touching board, counters or history."""
        seq = _now_seq(data)
        data["last_move"] = {"seq": seq, "type": "blocked", "direction": direction, "reason": reason}
        label = DIRECTION_LABELS[direction]
        if reason == "box":
            text = f"向{label}是叠在一起的两只木箱，推不动。这一步没有改动棋盘，换个方向或先绕到侧面吧。"
        else:
            text = f"向{label}被墙挡住了，没有移动。这一步没有改动棋盘，换个方向试试。"
        return Turn(text, "playful", generated=True)

    # ------------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        if not self._data_ok(data):
            return Turn("这局推箱子的状态还不完整，点「再来一局」重新开始吧。", generated=True)
        parsed = parse_move(text)
        if parsed is None:
            return Turn("没认出这一步操作。可以点方向按钮、按方向键或 WASD；格式不对或未知的输入不会生效。",
                        generated=True)
        kind, value = parsed
        if kind == "action":
            if value == "undo":
                return self._undo(data)
            if value == "reset":
                return self._reset(data)
            return self._next(data)
        return self._move(data, value)

    def _move(self, data, direction):
        status = data["status"]
        if status == "stopped":
            return Turn("这一局已经收起来了，想继续可以点「再来一局」重新从第一关开始。", generated=True)
        if status == "won":
            return Turn("七关已经全部通关啦，想再玩可以点「再来一局」。", generated=True)
        if status == "level_complete":
            return Turn(
                f"第 {data['level'] + 1} 关已经完成啦，点「下一关」继续；这一步没有改动棋盘。",
                generated=True,
            )
        dr, dc = DELTAS[direction]
        pr, pc = data["player"]
        boxes = self._box_set(data)
        nxt = (pr + dr, pc + dc)
        rows, cols = data["rows"], data["cols"]
        if not (0 <= nxt[0] < rows and 0 <= nxt[1] < cols) or nxt in {tuple(c) for c in data["walls"]}:
            return self._set_blocked(data, direction, "wall")
        pushed = nxt in boxes
        event_from = event_to = None
        if pushed:
            dest = (nxt[0] + dr, nxt[1] + dc)
            if not (0 <= dest[0] < rows and 0 <= dest[1] < cols) or dest in {tuple(c) for c in data["walls"]}:
                return self._set_blocked(data, direction, "wall")
            if dest in boxes:
                return self._set_blocked(data, direction, "box")
            boxes.remove(nxt)
            boxes.add(dest)
            data["boxes"] = sorted([cell[0], cell[1]] for cell in boxes)
            data["pushes"] += 1
            data["total_pushes"] += 1
            event_from, event_to = [nxt[0], nxt[1]], [dest[0], dest[1]]
            entry = {"direction": direction, "pushed": True, "box_from": event_from}
        else:
            entry = {"direction": direction, "pushed": False, "box_from": None}
        data["player"] = [nxt[0], nxt[1]]
        data["moves"] += 1
        data["total_moves"] += 1
        data["history"].append(entry)
        if len(data["history"]) > MAX_HISTORY:
            del data["history"][:-MAX_HISTORY]
        data["hint"] = None

        seq = _now_seq(data)
        if pushed:
            data["last_move"] = {"seq": seq, "type": "push", "direction": direction,
                                 "pushed": True, "from": event_from, "to": event_to}
        else:
            data["last_move"] = {"seq": seq, "type": "move", "direction": direction, "pushed": False}

        if self._boxes_on_goal(data) >= self._goal_count(data):
            return self._clear_level(data, direction, pushed, event_from, event_to)
        return Turn(
            f"{_direction_phrase(direction, pushed)}。{self._progress_text(data)}。",
            "playful", generated=True,
        )

    def _clear_level(self, data, direction, pushed, event_from=None, event_to=None):
        level = data["level"]
        data["levels_cleared"] = max(data.get("levels_cleared", 0), level + 1)
        data["hint"] = None
        seq = _now_seq(data)
        event = {"seq": seq, "type": "win", "direction": direction, "pushed": pushed}
        clear_event = {"seq": seq, "type": "level_clear", "direction": direction, "pushed": pushed}
        if pushed and event_from is not None and event_to is not None:
            event["from"] = event_from
            event["to"] = event_to
            clear_event["from"] = event_from
            clear_event["to"] = event_to
        if level >= TOTAL_LEVELS - 1:
            data["status"] = "won"
            data["last_move"] = event
            extra = "最后一推漂亮！" if pushed else "最后一步收尾漂亮！"
            return Turn(
                f"{extra}第 {level + 1}/{TOTAL_LEVELS} 关「{LEVEL_NAMES[level].split(' · ', 1)[-1]}」完成——"
                f"七间仓库全部清空！全程共走了 {data['total_moves']} 步、推箱 {data['total_pushes']} 次，"
                "每一只木箱都回到了该在的地方。想再挑战可以点「再来一局」。",
                "impressed", True, "puzzle_win", generated=True,
            )
        data["status"] = "level_complete"
        data["last_move"] = clear_event
        return Turn(
            f"过关啦！第 {level + 1}/{TOTAL_LEVELS} 关「{LEVEL_NAMES[level].split(' · ', 1)[-1]}」完成，"
            f"本关 {data['moves']} 步、推箱 {data['pushes']} 次。"
            f"点「下一关」进入第 {level + 2} 关；也可以先撤销/重置——不过过关后就不必啦，直接前进吧。",
            "impressed", generated=True,
        )

    def _undo(self, data):
        status = data["status"]
        if status == "stopped":
            return Turn("这一局已经收起来了，点「再来一局」重新开始后再来撤销吧。", generated=True)
        if status == "won":
            return Turn("七关已经全部通关啦，没有可以撤销的步骤；想再玩可以点「再来一局」。", generated=True)
        if status == "level_complete":
            return Turn("本关已经完成，点「下一关」继续就好；过关后不能再撤销。这一步没有改动棋盘。",
                        generated=True)
        history = data["history"]
        if not history:
            return Turn("现在还没有可以撤销的步骤。先走一步，或者觉得卡住时点「重置」重开本关。",
                        generated=True)
        entry = history.pop()
        direction = entry.get("direction")
        pushed = bool(entry.get("pushed"))
        if direction not in DELTAS:
            return Turn("撤销记录有点问题，这一步没有改动棋盘；可以点「重置」重开本关。", generated=True)
        dr, dc = DELTAS[direction]
        pr, pc = data["player"]
        prev_player = [pr - dr, pc - dc]
        if pushed:
            box_from = entry.get("box_from")
            boxes = self._box_set(data)
            box_now = (pr + dr, pc + dc)
            if isinstance(box_from, (list, tuple)) and len(box_from) == 2:
                boxes.discard(box_now)
                boxes.add((box_from[0], box_from[1]))
                data["boxes"] = sorted([cell[0], cell[1]] for cell in boxes)
            data["pushes"] = max(0, data["pushes"] - 1)
        data["player"] = prev_player
        data["moves"] = max(0, data["moves"] - 1)
        data["hint"] = None
        seq = _now_seq(data)
        data["last_move"] = {"seq": seq, "type": "undo", "direction": direction, "pushed": pushed}
        return Turn(
            f"已撤销上一步（{_direction_phrase(direction, pushed)}）。{self._progress_text(data)}。",
            "playful", generated=True,
        )

    def _reset(self, data):
        status = data["status"]
        if status == "stopped":
            return Turn("这一局已经收起来了，点「再来一局」重新开始吧。", generated=True)
        if status == "won":
            return Turn("七关已经全部通关啦，想再玩可以点「再来一局」；这一下没有改动棋盘。", generated=True)
        if status == "level_complete":
            return Turn("本关已经完成，点「下一关」继续就好；重置只对进行中的关卡有效。这一步没有改动棋盘。",
                        generated=True)
        level = data["level"]
        spec = _LEVEL_SPECS[level]
        data["boxes"] = _cells_to_lists(spec["boxes"])
        data["player"] = list(spec["player"])
        data["moves"] = 0
        data["pushes"] = 0
        data["history"] = []
        data["hint"] = None
        seq = _now_seq(data)
        data["last_move"] = {"seq": seq, "type": "reset", "level": level + 1}
        return Turn(
            f"已重置第 {level + 1} 关「{LEVEL_NAMES[level].split(' · ', 1)[-1]}」：木箱和玩家回到开局位置，"
            "本关步数清零。前面的关卡进度不受影响，慢慢想。",
            "playful", generated=True,
        )

    def _next(self, data):
        status = data["status"]
        if status == "stopped":
            return Turn("这一局已经收起来了，点「再来一局」重新开始吧。", generated=True)
        if status == "won":
            return Turn("已经到最后一关并且通关啦，没有下一关了；想再玩可以点「再来一局」。", generated=True)
        if status != "level_complete":
            return Turn(
                f"这一关还没完成（{self._boxes_on_goal(data)}/{self._goal_count(data)} 个木箱在目标上），"
                "把所有木箱都推上目标后才能进入下一关。这一步没有改动棋盘。",
                generated=True,
            )
        level = data["level"]
        if level + 1 >= TOTAL_LEVELS:
            return Turn("已经到最后一关啦，没有下一关了。", generated=True)
        next_index = level + 1
        fresh = self._level_state(
            next_index,
            total_moves=data["total_moves"],
            total_pushes=data["total_pushes"],
            levels_cleared=data.get("levels_cleared", level + 1),
        )
        fresh["event_seq"] = data.get("event_seq", 0) + 1
        fresh["last_move"] = {"seq": fresh["event_seq"], "type": "next", "level": next_index + 1}
        data.clear()
        data.update(fresh)
        spec = _LEVEL_SPECS[next_index]
        return Turn(
            f"进入第 {next_index + 1}/{TOTAL_LEVELS} 关「{LEVEL_NAMES[next_index].split(' · ', 1)[-1]}」："
            f"{spec['rows']}×{spec['cols']} 的场地，{len(spec['boxes'])} 只木箱要就位。"
            "前面完成的关卡已经记下，接着推吧！",
            "curious", generated=True,
        )

    # -------------------------------------------------------------------- hint
    def hint(self, data):
        """Return one safe next step (or accurate undo/reset advice); never mutate board."""
        if not self._data_ok(data):
            return Turn("这局推箱子的状态还不完整，点「再来一局」重新开始吧。", generated=True)
        status = data["status"]
        if status == "won":
            return Turn("七关已经全部通关啦，不需要提示了；想再玩可以点「再来一局」。", generated=True)
        if status == "stopped":
            return Turn("这一局已经收起来了，点「再来一局」重新开始后再要提示吧。", generated=True)
        if status == "level_complete":
            data["hint"] = None
            return Turn("本关已经完成了，点「下一关」继续下一间仓库就好。提示没有改动棋盘。",
                        "curious", generated=True)
        cols = data["cols"]
        solver = _HintSolver(data["rows"], cols,
                             [cell[0] * cols + cell[1] for cell in data["walls"]],
                             [cell[0] * cols + cell[1] for cell in data["targets"]])
        flat_boxes = [cell[0] * cols + cell[1] for cell in data["boxes"]]
        flat_player = data["player"][0] * cols + data["player"][1]
        outcome, pushes, steps = solver.solve(flat_boxes, flat_player)
        if outcome == "solved" and steps:
            direction = steps[0]
            dr, dc = DELTAS[direction]
            pr, pc = data["player"]
            kind = "push" if (pr + dr, pc + dc) in self._box_set(data) else "move"
            data["hint"] = {"direction": direction, "kind": kind}
            label = DIRECTION_LABELS[direction]
            if kind == "push":
                text = (f"提示：下一步向{label}走一步，把面前的木箱往前推一格。"
                        "这一步走完后局面仍然可解；提示只标出方向，不会改动棋盘，也不计步。")
            else:
                text = (f"提示：下一步向{label}走一步，先把位置绕好（这一下还不推箱子）。"
                        "这一步走完后局面仍然可解；提示只标出方向，不会改动棋盘，也不计步。")
            return Turn(text, "curious", generated=True)
        data["hint"] = None
        if outcome == "unsolvable":
            return Turn(
                "按现在的摆法，已经没有办法把所有木箱都推上目标了。"
                "可以点「撤销」回退上一步，或者点「重置」重开本关；提示不会改动棋盘。",
                "relaxed", generated=True,
            )
        return Turn(
            "这个局面有点绕，我暂时没算出可靠的下一步。可以点「撤销」回退上一步，或「重置」本关重新来；"
            "提示不会改动棋盘。",
            "relaxed", generated=True,
        )

    # ---------------------------------------------------------------- endings
    def concede(self, data):
        if not isinstance(data, dict):
            return Turn("这局先放在这里，下次再一起玩。", "relaxed", True, "stopped", generated=True)
        status = data.get("status")
        if status == "won":
            return Turn("七关推箱子已经全部通关啦，这局完成得很漂亮。想再玩可以点「再来一局」。",
                        "impressed", True, "puzzle_win", generated=True)
        if status == "stopped":
            return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)
        data["hint"] = None
        if status == "level_complete":
            data["status"] = "stopped"
            seq = _now_seq(data)
            data["last_move"] = {"seq": seq, "type": "stopped"}
            return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)
        data["status"] = "stopped"
        seq = _now_seq(data)
        data["last_move"] = {"seq": seq, "type": "stopped"}
        return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)

    def _stopped_facts(self, data):
        level = data.get("level", 0)
        title = LEVEL_NAMES[level].split(" · ", 1)[-1] if 0 <= level < TOTAL_LEVELS else ""
        on_goal = self._boxes_on_goal(data) if isinstance(data.get("boxes"), list) else 0
        goal_count = self._goal_count(data) if isinstance(data.get("targets"), list) else 0
        cleared = data.get("levels_cleared", 0)
        if data.get("status") == "stopped" and goal_count and on_goal >= goal_count:
            head = (f"这局推箱子先收在这里：已完成第 {level + 1}/{TOTAL_LEVELS} 关「{title}」"
                    f"（共完成 {cleared} 关），全程 {data.get('total_moves', 0)} 步、推箱 {data.get('total_pushes', 0)} 次。")
        else:
            head = (f"这局推箱子先收在这里：停在第 {level + 1}/{TOTAL_LEVELS} 关「{title}」，"
                    f"已有 {on_goal}/{goal_count} 个木箱就位，本关 {data.get('moves', 0)} 步、推箱 {data.get('pushes', 0)} 次，"
                    f"已通关 {cleared} 关。")
        return head + "想继续时点「再来一局」，会从第一关重新开始。"

    # ------------------------------------------------------------- text / copy
    def opening(self, data):
        level = data.get("level", 0)
        spec = _LEVEL_SPECS[level]
        return Turn(
            f"推箱子开始啦！一共 {TOTAL_LEVELS} 关，从第 1 关「{LEVEL_NAMES[0].split(' · ', 1)[-1]}」出发。"
            f"这一关是 {spec['rows']}×{spec['cols']} 的仓库，{len(spec['boxes'])} 只木箱要推到花纹目标上。"
            "用方向键 / WASD、手机滑动，或者屏幕上的方向按钮移动小人：前面是木箱就推一格，"
            "但木箱后面是墙或另一只木箱就推不动，把木箱推进死角也会卡住。"
            "全部木箱都落在目标上就过关，再点「下一关」继续；卡住了可以「撤销」「重置」，"
            "也可以点「提示」看下一步往哪走。加油！",
            "playful", generated=True,
        )

    def instructions(self, data):
        return (
            "推箱子（Sokoban）是单人益智挑战：共 7 关，由易到难，每关是 7×7 到 10×10 的封闭小仓库。"
            "地图字符： # 是墙，- 或空格是地板，. 是目标花纹，$ 是木箱，* 是已在目标上的木箱，"
            "@ 是玩家，+ 是站在目标上的玩家。每关木箱数与目标数相同（1 到 4 只）。"
            "玩家每回合向上/下/左/右移动一格：前方是空地就只是走过去；前方是木箱时尝试把它向同方向推一格，"
            "如果木箱后方是墙、边界或另一只木箱，就推不动（这一步不改变棋盘，也不计步）。"
            "当本关所有木箱都在目标上时过关：第 1–6 关过关后 status 为 level_complete、level_complete 为 true，"
            "需要再点「下一关」（提交 {\"action\":\"next\"}）才进入下一关；最后一关（第 7 关）完成时直接结束本局，"
            "outcome 为 puzzle_win。主动结束或中途放弃（concede）outcome 为 stopped。"
            "操作协议（全部经服务端校验，白名单）：纯字符串方向 up/down/left/right，也接受 WASD（w/a/s/d）、"
            "u/l/r、ArrowUp/ArrowLeft/ArrowDown/ArrowRight、↑/↓/←/→ 和 上/下/左/右；"
            "JSON 对象 {\"direction\":\"up\"} 或 {\"action\":\"up\"} 表示移动；"
            "{\"action\":\"undo\"} 撤销上一步（推箱也会把木箱退回原位，最多保留最近 100 步）；"
            "{\"action\":\"reset\"} 重置当前关卡（木箱、玩家、本关步数与撤销历史回到开局；已通关进度保留）；"
            "{\"action\":\"next\"} 进入下一关（仅当本关已完成且不是最后一关，否则无害提示、不改变状态）。"
            "纯字符串 undo/reset/next 同样可用。坏 JSON、非对象、未知方向、额外字段、超长或类型错误的输入"
            "一律忽略，不改变任何状态、不计步，也不会消耗随机数（本游戏完全确定、不依赖随机数）。"
            "提示（hint）：在「更多」里点「提示」，服务端用求解器从当前局面算出下一步安全走法，"
            "只在 public 的 hint 字段标出方向（move 或 push），不自动走、不改变棋盘、不计步、不公开整条解法；"
            "若当前摆法已无解，会准确建议「撤销」或「重置」；每次有效移动/撤销/重置后 hint 清空。"
            "public 只暴露白名单字段：rows、cols、level（1 起）、total_levels、level_name、walls、floor、"
            "targets、boxes、player（坐标均为 [行, 列] 列表）、moves、pushes、total_moves、total_pushes、"
            "undo_available、level_complete、status、goal_count、boxes_on_goal、levels_cleared、hint、last_move；"
            "不返回后续关卡、关卡全文、解法、历史记录或内部状态。"
            "网页界面：方向按钮 D-pad、键盘方向键/WASD、在棋盘上滑动都能移动；「撤销」「重置」"
            "按钮就在棋盘旁，提示在「更多」菜单中；过关后会出现清晰的「下一关」按钮。所有按钮文案都能在 390px 宽的手机上完整显示。"
        )

    def describe_action(self, data, text):
        parsed = parse_move(text)
        if parsed is None:
            return "尝试执行无效的推箱子操作（已忽略）"
        kind, value = parsed
        if kind == "direction":
            return f"在推箱子中{DIRECTION_LABELS[value]}移（{value}）"
        if value == "undo":
            return "撤销推箱子的上一步"
        if value == "reset":
            return "重置推箱子当前关卡"
        return "进入推箱子的下一关"

    def scene_details(self, view):
        if not isinstance(view, dict):
            return None
        total_levels = self._view_int(view, "total_levels", TOTAL_LEVELS)
        if total_levels <= 0:
            total_levels = TOTAL_LEVELS
        level = max(1, min(total_levels, self._view_int(view, "level", 1)))
        goal_count = max(0, self._view_int(view, "goal_count", 0))
        boxes_on_goal = max(0, min(goal_count, self._view_int(view, "boxes_on_goal", 0)))
        moves = max(0, self._view_int(view, "moves", 0))
        pushes = max(0, self._view_int(view, "pushes", 0))
        total_moves = max(0, self._view_int(view, "total_moves", moves))
        total_pushes = max(0, self._view_int(view, "total_pushes", pushes))
        cleared = max(0, min(total_levels, self._view_int(view, "levels_cleared", 0)))
        status = view.get("status") if view.get("status") in STATUSES else ("won" if view.get("outcome") == "puzzle_win" else "unknown")
        outcome = view.get("outcome") if isinstance(view.get("outcome"), str) else ""
        level_complete = bool(view.get("level_complete")) or status in ("level_complete", "won")
        level_name = view.get("level_name") if isinstance(view.get("level_name"), str) else ""
        short_name = level_name.split(" · ", 1)[-1] if level_name else ""
        last_action = self._event_summary(view.get("last_move"))
        hint = _hint_view(view.get("hint"))
        hint_text = (f"提示：下一步可{DIRECTION_LABELS[hint['direction']]}移"
                     + ("并推箱" if hint["kind"] == "push" else "") + "（仅建议，未改动棋盘）") if hint else ""
        head = f"推箱子（第 {level}/{total_levels} 关" + (f"「{short_name}」" if short_name else "") + "）"
        if status == "won" or outcome == "puzzle_win":
            summary = (f"{head}：七关全部通关！全程共 {total_moves} 步、推箱 {total_pushes} 次，"
                       f"最后一关 {moves} 步。")
        elif status == "stopped":
            summary = (f"{head}：已主动结束本局，停在第 {level}/{total_levels} 关，"
                       f"已有 {boxes_on_goal}/{goal_count} 个木箱就位，本关 {moves} 步、推箱 {pushes} 次，"
                       f"已通关 {cleared}/{total_levels} 关，全程 {total_moves} 步、推箱 {total_pushes} 次。")
        elif status == "level_complete" or level_complete:
            summary = (f"{head}：本关完成（{boxes_on_goal}/{goal_count} 个木箱就位），"
                       f"本关 {moves} 步、推箱 {pushes} 次，等待点「下一关」继续。")
        else:
            summary = (f"{head}：已有 {boxes_on_goal}/{goal_count} 个木箱推上目标，"
                       f"本关 {moves} 步、推箱 {pushes} 次，已通关 {cleared}/{total_levels} 关。")
            if last_action:
                summary += f"最近动作：{last_action}。"
        if hint_text and status == "playing":
            summary += f"{hint_text}。"
        return {
            "summary": summary,
            "progress": f"{boxes_on_goal}/{goal_count}",
            "level": level,
            "total_levels": total_levels,
            "level_name": level_name,
            "moves": moves,
            "pushes": pushes,
            "total_moves": total_moves,
            "total_pushes": total_pushes,
            "boxes_on_goal": boxes_on_goal,
            "goal_count": goal_count,
            "levels_cleared": cleared,
            "level_complete": level_complete,
            "status": status,
            "outcome": outcome,
            "last_action": last_action,
            "hint": hint_text,
        }

    @staticmethod
    def _event_summary(event):
        if not isinstance(event, dict):
            return ""
        kind = event.get("type")
        direction = event.get("direction") if event.get("direction") in DIRECTIONS else ""
        label = DIRECTION_LABELS.get(direction, "")
        if kind == "start":
            return "新一局开始"
        if kind == "move" and direction:
            return f"向{label}走了一步"
        if kind == "push" and direction:
            return f"向{label}推了一格木箱"
        if kind == "blocked" and direction:
            return f"向{label}尝试移动但被挡住了（没有生效）"
        if kind == "undo" and direction:
            return f"撤销了向{label}的{'推箱' if event.get('pushed') else '移动'}"
        if kind == "reset":
            return f"重置了第 {event.get('level', '?')} 关"
        if kind == "next":
            return f"进入了第 {event.get('level', '?')} 关"
        if kind == "level_clear" and direction:
            return f"向{label}{'推箱' if event.get('pushed') else '移动'}，完成了本关"
        if kind == "win" and direction:
            return f"向{label}{'推箱' if event.get('pushed') else '移动'}，通关最后一关"
        if kind == "stopped":
            return "主动结束了本局"
        return ""

    @staticmethod
    def _view_int(view, key, default):
        value = view.get(key)
        if type(value) is int:
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return default
