"""九子棋 (Nine Men's Morris): 24 points on a 7x7 grid, three rings + four spokes.

Rules implemented here
----------------------
* ``points`` is a list of 24 cells: ``0`` empty, ``1`` 青 (Qing: human / seat 0
  / party team, always first), ``2`` 朱 (Zhu: AI / seat 1, second).  Point
  numbers and coordinates follow :data:`COORDINATES` exactly: the outer ring
  is 0..7 clockwise from the top-left, the middle ring 8..15 and the inner
  ring 16..23, each clockwise from its top-left corner.  The 7x7 board grid
  coordinates (row, col) are ``COORDINATES[p]``.
* Placing stage (``stage == "placing"``): players alternately drop one of
  their nine stones on any empty point.  The stage becomes ``"moving"`` the
  moment both sides have placed all nine stones.  ``unplaced`` tracks the
  supply left for each side.
* A mill is any of the 16 triples in :data:`MILLS`.  If the stone just placed
  or moved completes one (or two) mill line(s), the same player must remove
  exactly one opposing stone.  A stone that is itself in a completed opposing
  mill may not be removed unless *every* opposing stone on the board is in a
  mill.  The removal is its own action: ``must_remove`` stays true and ``next``
  stays with the player who formed the mill until the removal is committed.
  If the opponent has no stone on the board there is nothing to remove and the
  turn simply passes.
* Moving stage: a stone moves to an adjacent empty point along
  :data:`NEIGHBORS` (ring neighbours + spokes).  When a side has exactly three
  stones on the board it may fly to *any* empty point.
* A side loses when its on-board + unplaced total falls below three
  (``fewer_than_three``), or when it has no legal move in the moving stage
  (``no_moves``).  Resignation is ``resigned``; the shell's "放弃本局" is
  ``stopped`` / ``abandoned`` (no winner, not counted).
* Draw: 40 consecutive successful moves in the moving stage without a
  removal (both sides combined) -> ``draw`` / ``move_limit``.  A successful
  removal resets the counter; the removal itself does not advance it and
  placing moves never count.
* Outcomes use the repository convention, always relative to seat 0 (青):
  ``user_won`` / ``bot_won`` / ``draw`` / ``stopped``.  PvP views keep this
  seat-0 convention; the shared shell mirrors them for seat 1.  ``next`` uses
  ``"human"`` for 青 (seat 0) and ``"ai"`` for 朱 (seat 1) even in PvP.
* ``public`` / ``advance`` / ``hint`` / the AI and the search all re-derive the
  position from ``points``, ``stage``, ``unplaced``, ``next``, ``must_remove``
  and ``quiet_moves``: stored convenience fields (mills, removable, legal,
  flying, terminal flags) are never trusted.  A fixture that says
  ``status="playing"`` but shows fewer than three stones or a blocked side is
  projected (and played) as finished, and a ``must_remove`` fixture exposes
  only ``remove`` actions.

AI: iterative-deepening negamax with alpha-beta over the public position
(bitmasks for the 24 points), a node/time budget, mill-aware move ordering and
a heuristic of material, mills, two-in-a-row threats, double-mill points,
positional value, flying and mobility.  The engine searches the forced removal
inside the same turn; ``ai_turn`` executes a move and, if it formed a mill,
the following removal before returning.  Randomness only breaks exact ties.
"""

from __future__ import annotations

import asyncio
import json
import random
import time

from .game_api import BOARD_GAMES, Game, Turn

NINE_MORRIS_KEYS = ("nine_morris",)

POINT_COUNT = 24
STONES = 9
EMPTY = 0
QING = 1          # seat 0 / "human" / party team / first player
ZHU = 2           # seat 1 / "ai" / second player
HUMAN = QING
AI = ZHU
SIDES = ("human", "ai")
SEAT_SIDES = {0: "human", 1: "ai"}
SIDE_PIECES = {"human": QING, "ai": ZHU}
STATUSES = ("playing", "user_won", "bot_won", "draw", "stopped")
TERMINAL = frozenset(("user_won", "bot_won", "draw", "stopped"))
RESULT_STATUSES = frozenset(("user_won", "bot_won", "draw"))
END_REASONS = frozenset(("fewer_than_three", "no_moves", "move_limit", "resigned", "abandoned"))
RECENT_LIMIT = 12
QUIET_LIMIT = 40

AI_DELAY = 0.48
AI_TIME_LIMIT = 0.36
AI_REMOVE_TIME_LIMIT = 0.12
AI_NODE_LIMIT = 36000
AI_MAX_DEPTH = 6
HINT_TIME_LIMIT = 0.20
HINT_NODE_LIMIT = 14000
HINT_MAX_DEPTH = 5

WIN_SCORE = 1_000_000
_INF = WIN_SCORE * 10

# Point -> (row, col) on the 7x7 grid, clockwise on each ring.
COORDINATES = (
    (0, 0), (0, 3), (0, 6), (3, 6), (6, 6), (6, 3), (6, 0), (3, 0),
    (1, 1), (1, 3), (1, 5), (3, 5), (5, 5), (5, 3), (5, 1), (3, 1),
    (2, 2), (2, 3), (2, 4), (3, 4), (4, 4), (4, 3), (4, 2), (3, 2),
)

# The 16 mill lines: 4 per ring + 4 spoke lines.
MILLS = (
    (0, 1, 2), (2, 3, 4), (4, 5, 6), (6, 7, 0),
    (8, 9, 10), (10, 11, 12), (12, 13, 14), (14, 15, 8),
    (16, 17, 18), (18, 19, 20), (20, 21, 22), (22, 23, 16),
    (1, 9, 17), (3, 11, 19), (5, 13, 21), (7, 15, 23),
)

_RINGS = (
    (0, 1, 2, 3, 4, 5, 6, 7),
    (8, 9, 10, 11, 12, 13, 14, 15),
    (16, 17, 18, 19, 20, 21, 22, 23),
)
_SPOKES = ((1, 9, 17), (3, 11, 19), (5, 13, 21), (7, 15, 23))


def _build_neighbors():
    """Ring neighbours + the 8 spoke edges.  Degree is 2, 3 or 4 (32 edges)."""
    adjacency = {index: set() for index in range(POINT_COUNT)}
    for ring in _RINGS:
        for i in range(8):
            a, b = ring[i], ring[(i + 1) % 8]
            adjacency[a].add(b)
            adjacency[b].add(a)
    for spoke in _SPOKES:
        for a, b in zip(spoke, spoke[1:]):
            adjacency[a].add(b)
            adjacency[b].add(a)
    return tuple(tuple(sorted(adjacency[index])) for index in range(POINT_COUNT))


NEIGHBORS = _build_neighbors()
NEIGHBOR_MASKS = tuple(sum(1 << q for q in NEIGHBORS[p]) for p in range(POINT_COUNT))
MILL_MASKS = tuple(sum(1 << p for p in line) for line in MILLS)
MILL_MASKS_BY_POINT = tuple(
    tuple(mask for mask in MILL_MASKS if mask & (1 << p)) for p in range(POINT_COUNT)
)
ALL_MASK = (1 << POINT_COUNT) - 1
_EDGE_COUNT = sum(len(neighbors) for neighbors in NEIGHBORS) // 2

# Static positional value: inner ring > middle ring > outer ring, plus a small
# bonus for the high-degree "hub" points (9, 11, 13, 15 and the inner edge
# midpoints).  Used by both move ordering and the evaluation.
_RING_VALUE = (1, 2, 3)
_POINT_WEIGHTS = tuple(
    _RING_VALUE[p // 8] + (2 if len(NEIGHBORS[p]) >= 4 else 1 if len(NEIGHBORS[p]) == 3 else 0)
    for p in range(POINT_COUNT)
)

_RING_NAMES = ("外环", "中环", "内环")
_POS_NAMES = ("左上角", "上边中点", "右上角", "右边中点", "右下角", "下边中点", "左下角", "左边中点")

_BROKEN_STATE_TEXT = (
    "这局棋的存档好像缺了一角，暂时没法接着走；可以点“再来一局”重新摆一盘。"
)
_BROKEN_VIEW_RULES = "这局棋的存档不完整，暂时无法展示规则；可以点“再来一局”重新开始。"

_COORDINATES = (
    "棋盘是 7×7 网格上的 24 个点，按三层方环 + 4 条辐条相连；点号 0–23："
    "外环 0:(0,0)、1:(0,3)、2:(0,6)、3:(3,6)、4:(6,6)、5:(6,3)、6:(6,0)、7:(3,0)；"
    "中环 8:(1,1)、9:(1,3)、10:(1,5)、11:(3,5)、12:(5,5)、13:(5,3)、14:(5,1)、15:(3,1)；"
    "内环 16:(2,2)、17:(2,3)、18:(2,4)、19:(3,4)、20:(4,4)、21:(4,3)、22:(4,2)、23:(3,2)。"
    "括号里是（行,列），均从 0 起算。points[p]：0=空，1=青子（先手/席 0/你或好友队），2=朱子（后手/席 1/伙伴）。"
    "成三线（磨坊）共 16 条：外环 [0,1,2]、[2,3,4]、[4,5,6]、[6,7,0]；"
    "中环 [8,9,10]、[10,11,12]、[12,13,14]、[14,15,8]；"
    "内环 [16,17,18]、[18,19,20]、[20,21,22]、[22,23,16]；"
    "辐条 [1,9,17]、[3,11,19]、[5,13,21]、[7,15,23]。"
    "邻接 = 同一环相邻点 + 辐条上的相邻连接（如 1-9、9-17），每点有 2、3 或 4 个邻点。"
)
_RULES_BRIEF = (
    "九子棋：双方各 9 子，青子先手。落子阶段轮流把己方棋子放到任意空点；"
    "落子或行棋后若新落点凑成一条三连（成三/磨坊），必须立刻提走对方一子——"
    "不能提对方已成三的棋子，除非对方在盘所有棋子都在成三中。"
    "双方 9 子放完后进入行棋阶段，每步沿线路移到相邻空点；在盘恰剩 3 子时可以任意飞子。"
    "对方在盘与待放合计不足 3 子，或行棋阶段无子可动，己方获胜；"
    "行棋阶段连续 40 手没有提子则和棋。"
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _int_or(value, default=0):
    return value if type(value) is int and value >= 0 else default


def _clamp_int(value, low, high, default=0):
    value = _int_or(value, default)
    return max(low, min(high, value))


def _clean_seat_names(value):
    names = []
    if isinstance(value, (list, tuple)):
        for item in list(value)[:2]:
            names.append(item.strip() if isinstance(item, str) and item.strip() else "")
    while len(names) < 2:
        names.append("")
    return names


def _is_pvp(data):
    return isinstance(data, dict) and bool(data.get("pvp"))


def _seat_names(data):
    names = _clean_seat_names(data.get("seat_names") if isinstance(data, dict) else None)
    return [names[0] or "玩家 1", names[1] or "玩家 2"]


def _points_ok(raw):
    """Strict shape check used by advance/AI/concede/abandon (not by public)."""
    if not isinstance(raw, (list, tuple)) or len(raw) != POINT_COUNT:
        return False
    return all(type(value) is int and value in (EMPTY, QING, ZHU) for value in raw)


def _safe_points(raw):
    """Defensive copy of ``points`` for projections: anything odd becomes 0."""
    points = [EMPTY] * POINT_COUNT
    if isinstance(raw, (list, tuple)):
        for index in range(min(POINT_COUNT, len(raw))):
            value = raw[index]
            if type(value) is int and value in (QING, ZHU):
                points[index] = value
    return points


def _safe_unplaced(raw, points, raw_stage=None):
    """Normalise ``unplaced``; works for a dict, a [human, ai] list, or missing.

    When the field is absent/invalid it is inferred from the board.  A state
    explicitly marked ``"moving"`` without ``unplaced`` means both supplies
    are exhausted, even if the board is not a full 18 stones (e.g. captures).
    """
    on_board = {"human": 0, "ai": 0}
    for value in points:
        if value == QING:
            on_board["human"] += 1
        elif value == ZHU:
            on_board["ai"] += 1
    supply = {"human": max(0, STONES - on_board["human"]), "ai": max(0, STONES - on_board["ai"])}
    fallback = {"human": 0, "ai": 0} if raw_stage == "moving" else supply

    def _valid(value):
        return value if type(value) is int and 0 <= value <= STONES else None

    result = None
    if isinstance(raw, dict):
        human = _valid(raw.get("human"))
        ai = _valid(raw.get("ai"))
        if human is not None and ai is not None:
            result = {"human": human, "ai": ai}
        elif human is not None or ai is not None:
            result = {"human": human if human is not None else fallback["human"],
                      "ai": ai if ai is not None else fallback["ai"]}
    elif isinstance(raw, (list, tuple)) and len(raw) >= 2:
        human = _valid(raw[0])
        ai = _valid(raw[1])
        if human is not None and ai is not None:
            result = {"human": human, "ai": ai}
    return result if result is not None else dict(fallback)


def _ring_pos(p):
    if p < 8:
        return "外环", _POS_NAMES[p]
    if p < 16:
        return "中环", _POS_NAMES[p - 8]
    return "内环", _POS_NAMES[p - 16]


def _point_text(p):
    """Chinese coordinate + ring/position description, e.g. for hints."""
    row, col = COORDINATES[p]
    ring, pos = _ring_pos(p)
    return f"第 {p} 点（{ring}·{pos}，第 {row + 1} 行第 {col + 1} 列）"


def _point_position(p):
    row, col = COORDINATES[p]
    return f"第 {row + 1} 行第 {col + 1} 列"


def _point_short(p):
    return f"第 {p} 点（{_ring_pos(p)[0]}·{_ring_pos(p)[1]}）"


def _clean_point(value):
    return value if type(value) is int and 0 <= value < POINT_COUNT else None


def _payload_index(value):
    """Strict 0..23 integer point index (booleans and floats are refused)."""
    return value if type(value) is int and 0 <= value < POINT_COUNT else None


def _mask_of(points, side):
    mask = 0
    for index, value in enumerate(points):
        if value == side:
            mask |= 1 << index
    return mask


def _mill_lines(points, side):
    return [list(line) for line in MILLS if all(points[p] == side for p in line)]


def _popcount(value):
    try:
        return value.bit_count()
    except AttributeError:  # pragma: no cover - Python < 3.8 fallback
        return bin(value).count("1")


def _bit_indices(mask):
    out = []
    while mask:
        low = mask & -mask
        out.append(low.bit_length() - 1)
        mask ^= low
    return out


def _mask_weight(mask):
    total = 0
    while mask:
        low = mask & -mask
        total += _POINT_WEIGHTS[low.bit_length() - 1]
        mask ^= low
    return total


def _mill_point_mask(mask):
    out = 0
    for line_mask in MILL_MASKS:
        if mask & line_mask == line_mask:
            out |= line_mask
    return out


def _mill_line_count(mask):
    count = 0
    for line_mask in MILL_MASKS:
        if mask & line_mask == line_mask:
            count += 1
    return count


def _mill_masks_through(mask, point):
    """Completed mill line masks (within ``mask``) that contain ``point``."""
    return [line_mask for line_mask in MILL_MASKS_BY_POINT[point] if mask & line_mask == line_mask]


def _threat_points(attacker_mask, other_mask):
    """Empty points at which ``attacker`` would complete a mill right now."""
    empties = ALL_MASK & ~(attacker_mask | other_mask)
    out = 0
    for point in _bit_indices(empties):
        if _mill_masks_through(attacker_mask | (1 << point), point):
            out |= 1 << point
    return out


def _clean_action(raw):
    """Return a safe copy of an action/recent record, or ``None``."""
    if not isinstance(raw, dict):
        return None
    action = raw.get("action")
    if action not in ("place", "move", "remove"):
        return None
    seat = raw.get("seat")
    piece = raw.get("piece")
    if type(seat) is not int or seat not in (0, 1):
        if type(piece) is int and piece in (QING, ZHU):
            seat = piece - 1
        else:
            return None
    if type(piece) is not int or piece not in (QING, ZHU):
        piece = seat + 1
    piece = seat + 1  # seat 0 is always Qing (1), seat 1 always Zhu (2)
    record = {"action": action, "seat": seat, "piece": piece}
    if action in ("place", "remove"):
        point = _clean_point(raw.get("point"))
        if point is None:
            return None
        record["point"] = point
        if action == "remove":
            record["removed"] = 3 - piece
            record["removed_seat"] = 1 - seat
    else:
        frm = _clean_point(raw.get("from"))
        to = _clean_point(raw.get("to"))
        if frm is None or to is None:
            return None
        record["from"] = frm
        record["to"] = to
    return record


def _code_of(action):
    if action["action"] == "place":
        return (0, action["point"])
    if action["action"] == "move":
        return (1, action["from"], action["to"])
    return (2, action["point"])


def _normal_actions(points, side, seat, flying):
    seat = int(seat)
    out = []
    for point in range(POINT_COUNT):
        if points[point] != side:
            continue
        targets = range(POINT_COUNT) if flying else NEIGHBORS[point]
        for target in targets:
            if points[target] == EMPTY:
                out.append({"action": "move", "from": point, "to": target, "seat": seat, "piece": side})
    return out


# ---------------------------------------------------------------------------
# The single source of truth: _derive (pure; shared by public/advance/AI/hint)
# ---------------------------------------------------------------------------
def _derive(points, stage=None, unplaced=None, next=None, must_remove=False, *,
            quiet_moves=0, quiet_limit=QUIET_LIMIT, status="playing", end_reason="",
            move_count=0):
    """Re-derive every rule fact from the board and the few stored flags.

    Returns a fresh plain dict.  Nothing here trusts stored ``mills`` /
    ``removable`` / ``legal`` / ``flying`` / terminal flags.  ``status`` may
    be a terminal value; when it is ``"playing"`` (or unknown) the board is
    checked for fewer-than-three, no-moves and the 40-quiet-move draw.
    """
    pts = _safe_points(points)
    on_board = {"human": 0, "ai": 0}
    for value in pts:
        if value == QING:
            on_board["human"] += 1
        elif value == ZHU:
            on_board["ai"] += 1
    raw_stage = stage if stage in ("placing", "moving") else None
    supply = _safe_unplaced(unplaced, pts, raw_stage)
    # ``unplaced`` is authoritative: any stone left to place means "placing";
    # both supplies exhausted means "moving" (even if the stored stage lags).
    derived_stage = "placing" if (supply["human"] > 0 or supply["ai"] > 0) else "moving"
    totals = {"human": on_board["human"] + supply["human"], "ai": on_board["ai"] + supply["ai"]}
    flying = {
        "human": derived_stage == "moving" and on_board["human"] == 3,
        "ai": derived_stage == "moving" and on_board["ai"] == 3,
    }
    mills = {"human": _mill_lines(pts, QING), "ai": _mill_lines(pts, ZHU)}
    mill_points_by_side = {
        "human": sorted({p for line in mills["human"] for p in line}),
        "ai": sorted({p for line in mills["ai"] for p in line}),
    }
    mill_points = sorted(set(mill_points_by_side["human"]) | set(mill_points_by_side["ai"]))
    mill_count = {"human": len(mills["human"]), "ai": len(mills["ai"])}

    raw_status = status if status in STATUSES else "playing"
    finished = raw_status in TERMINAL
    final_status = raw_status if finished else "playing"
    final_reason = ""
    if raw_status == "stopped":
        final_reason = "abandoned"
    elif finished:
        if isinstance(end_reason, str) and end_reason in END_REASONS:
            if raw_status == "draw" and end_reason in ("fewer_than_three", "no_moves", "resigned", "abandoned"):
                final_reason = "move_limit"
            elif raw_status in ("user_won", "bot_won") and end_reason in ("move_limit", "abandoned"):
                final_reason = ""
            else:
                final_reason = end_reason
        elif raw_status == "draw":
            final_reason = "move_limit"

    next_turn = next if next in SIDES else "human"
    quiet = _clamp_int(quiet_moves, 0, QUIET_LIMIT, 0)
    pending = bool(must_remove) and not finished
    side = SIDE_PIECES[next_turn]
    other = ZHU if side == QING else QING
    opp_name = "ai" if next_turn == "human" else "human"
    removable = []
    if pending and on_board[opp_name] > 0:
        mill_pts = set(mill_points_by_side[opp_name])
        opp_points = [index for index, value in enumerate(pts) if value == other]
        # Cannot remove an opponent stone that is part of a completed mill,
        # unless every opponent stone on the board is in a mill.
        removable = [p for p in opp_points if p not in mill_pts] or opp_points
    else:
        pending = False

    legal = []
    winner = ""
    if not finished:
        derived_status = ""
        reason = ""
        seat = 0 if next_turn == "human" else 1
        if totals["human"] < 3 or totals["ai"] < 3:
            if totals["human"] < 3 and totals["ai"] < 3:
                winner = "human" if totals["human"] >= totals["ai"] else "ai"
            elif totals["human"] < 3:
                winner = "ai"
            else:
                winner = "human"
            derived_status = "user_won" if winner == "human" else "bot_won"
            reason = "fewer_than_three"
        elif pending:
            legal = [{"action": "remove", "point": p, "seat": seat, "piece": side,
                      "removed": other, "removed_seat": 1 - seat} for p in removable]
        else:
            if derived_stage == "placing":
                if supply[next_turn] > 0:
                    legal = [{"action": "place", "point": p, "seat": seat, "piece": side}
                             for p in range(POINT_COUNT) if pts[p] == EMPTY]
            else:
                legal = _normal_actions(pts, side, seat, flying[next_turn])
            if derived_stage == "moving" and quiet >= QUIET_LIMIT:
                # The 40th quiet move itself ends the game as a draw; a pending
                # removal would have taken the ``pending`` branch above, and the
                # following removal resets the counter to zero.
                derived_status = "draw"
                reason = "move_limit"
            elif derived_stage == "moving" and not legal:
                winner = "ai" if next_turn == "human" else "human"
                derived_status = "user_won" if winner == "human" else "bot_won"
                reason = "no_moves"
        if derived_status:
            finished = True
            final_status = derived_status
            final_reason = reason
            if derived_status in ("user_won", "bot_won"):
                winner = "human" if derived_status == "user_won" else "ai"
            legal = []
            pending = False
            removable = []
    else:
        if final_status == "user_won":
            winner = "human"
        elif final_status == "bot_won":
            winner = "ai"

    return {
        "points": pts,
        "stage": derived_stage,
        "next": "finished" if finished else next_turn,
        "must_remove": pending,
        "unplaced": {"human": supply["human"], "ai": supply["ai"]},
        "on_board": dict(on_board),
        "pieces": dict(on_board),
        "totals": dict(totals),
        "total_pieces": dict(totals),
        "mills": {"human": [list(line) for line in mills["human"]],
                  "ai": [list(line) for line in mills["ai"]]},
        "mill_points": mill_points,
        "mill_points_by_side": mill_points_by_side,
        "mill_count": mill_count,
        "removable": removable,
        "legal": legal,
        "legal_moves": [dict(action) for action in legal],
        "flying": flying,
        "quiet_moves": quiet,
        "quiet_limit": QUIET_LIMIT,
        "move_count": _clamp_int(move_count, 0, 10 ** 7, 0),
        "status": final_status,
        "outcome": final_status if finished else "",
        "finished": finished,
        "end_reason": final_reason,
        "winner": winner,
    }


def _derive_state(data):
    if not isinstance(data, dict):
        return _derive([], None, None, None, False)
    return _derive(
        data.get("points"), data.get("stage"), data.get("unplaced"), data.get("next"),
        data.get("must_remove"), quiet_moves=data.get("quiet_moves"),
        quiet_limit=QUIET_LIMIT, status=data.get("status"), end_reason=data.get("end_reason"),
        move_count=data.get("move_count", 0),
    )


def _state_from_derived(derived):
    """Compact bitmask state for the search, viewed from the side to move."""
    points = derived["points"]
    side = SIDE_PIECES[derived["next"]]
    other = ZHU if side == QING else QING
    mine = 0
    opp = 0
    for index, value in enumerate(points):
        if value == side:
            mine |= 1 << index
        elif value == other:
            opp |= 1 << index
    unplaced = derived["unplaced"]
    other_name = "ai" if derived["next"] == "human" else "human"
    return (mine, opp, unplaced[derived["next"]], unplaced[other_name],
            bool(derived["must_remove"]), derived["quiet_moves"])


# ---------------------------------------------------------------------------
# AI search: iterative-deepening alpha-beta on bitmasks
# ---------------------------------------------------------------------------
class _SearchAbort(Exception):
    pass


class _Search:
    __slots__ = ("deadline", "node_limit", "nodes")

    def __init__(self, deadline, node_limit):
        self.deadline = deadline
        self.node_limit = max(1, int(node_limit))
        self.nodes = 0

    def tick(self):
        self.nodes += 1
        if self.nodes > self.node_limit:
            raise _SearchAbort
        if (self.nodes & 127) == 0 and time.monotonic() > self.deadline:
            raise _SearchAbort


def _search_actions(state):
    """All actions in the compact search encoding: (0,p) (1,from,to) (2,p)."""
    mine, opp, up_me, up_opp, must_remove, _quiet = state
    if must_remove:
        candidates = opp & ~_mill_point_mask(opp) or opp
        return [(2, p) for p in _bit_indices(candidates)]
    if up_me > 0:
        empties = ALL_MASK & ~(mine | opp)
        return [(0, p) for p in _bit_indices(empties)]
    empties = ALL_MASK & ~(mine | opp)
    out = []
    if _popcount(mine) == 3:
        for frm in _bit_indices(mine):
            for to in _bit_indices(empties):
                out.append((1, frm, to))
    else:
        for frm in _bit_indices(mine):
            for to in _bit_indices(NEIGHBOR_MASKS[frm] & empties):
                out.append((1, frm, to))
    return out


def _search_apply(state, code):
    """Apply one search action; returns ``(child_state, same_side_to_move)``."""
    mine, opp, up_me, up_opp, _must_remove, quiet = state
    kind = code[0]
    if kind == 0:
        point = code[1]
        new_mine = mine | (1 << point)
        new_up = up_me - 1
        if opp and _mill_masks_through(new_mine, point):
            return (new_mine, opp, new_up, up_opp, True, quiet), True
        return (opp, new_mine, up_opp, new_up, False, quiet), False
    if kind == 1:
        frm, to = code[1], code[2]
        new_mine = (mine & ~(1 << frm)) | (1 << to)
        new_quiet = min(quiet + 1, QUIET_LIMIT)
        if opp and _mill_masks_through(new_mine, to):
            return (new_mine, opp, up_me, up_opp, True, new_quiet), True
        return (opp, new_mine, up_opp, up_me, False, new_quiet), False
    point = code[1]
    new_opp = opp & ~(1 << point)
    return (new_opp, mine, up_opp, up_me, False, 0), False


def _score_actions(state, actions):
    """Tactical move ordering scores (higher first) for one search node."""
    if not actions:
        return []
    mine, opp, up_me, _up_opp, _must_remove, _quiet = state
    kind = actions[0][0]
    scored = []
    if kind == 2:  # removal
        for code in actions:
            point = code[1]
            score = _POINT_WEIGHTS[point] * 2
            for line_mask in MILL_MASKS_BY_POINT[point]:
                opp_in = _popcount(opp & line_mask)
                mine_in = _popcount(mine & line_mask)
                if mine_in == 0 and opp_in == 2:
                    score += 40          # breaks a two-in-a-row threat
                elif mine_in == 3:
                    score += 30          # only possible when all stones are in mills
            scored.append((score, code))
        return scored
    if kind == 0:  # placing
        opp_threats = _threat_points(opp, mine)
        for code in actions:
            point = code[1]
            if _mill_masks_through(mine | (1 << point), point):
                scored.append((100000, code))
                continue
            score = 0
            for line_mask in MILL_MASKS_BY_POINT[point]:
                mine_in = _popcount(mine & line_mask)
                opp_in = _popcount(opp & line_mask)
                if mine_in == 1 and opp_in == 0:
                    score += 10
                if opp_in == 2:
                    score += 80
            if opp_threats & (1 << point):
                score += 90
            score += _POINT_WEIGHTS[point] * 2
            scored.append((score, code))
        return scored
    # moving
    opp_threats = _threat_points(opp, mine)
    own_milled = _mill_point_mask(mine)
    for code in actions:
        frm, to = code[1], code[2]
        new_mine = (mine & ~(1 << frm)) | (1 << to)
        if _mill_masks_through(new_mine, to):
            scored.append((100000, code))
            continue
        score = 0
        if opp_threats & (1 << to):
            score += 100
        if opp_threats & (1 << frm):
            score -= 85
        if own_milled & (1 << frm):
            for line_mask in MILL_MASKS_BY_POINT[frm]:
                if mine & line_mask == line_mask and (new_mine & line_mask) != line_mask:
                    score -= 90
                    break
        score += (_POINT_WEIGHTS[to] - _POINT_WEIGHTS[frm]) * 2
        scored.append((score, code))
    return scored


def _mobility(own, other):
    count = _popcount(own)
    if count == 0:
        return 0
    empties = ALL_MASK & ~(own | other)
    if count == 3:
        return _popcount(empties)
    total = 0
    for point in _bit_indices(own):
        total += _popcount(NEIGHBOR_MASKS[point] & empties)
    return total


def _evaluate(state):
    """Heuristic value from the perspective of the side to move."""
    mine, opp, up_me, up_opp, _must_remove, _quiet = state
    mine_count = _popcount(mine)
    opp_count = _popcount(opp)
    score = 100 * ((mine_count + up_me) - (opp_count + up_opp))
    score += 22 * (_mill_line_count(mine) - _mill_line_count(opp))
    for line_mask in MILL_MASKS:
        mine_in = _popcount(mine & line_mask)
        opp_in = _popcount(opp & line_mask)
        if mine_in == 2 and opp_in == 0:
            score += 9
        elif opp_in == 2 and mine_in == 0:
            score -= 10
    score += 2 * (_mask_weight(mine) - _mask_weight(opp))
    if up_me == 0 and up_opp == 0:
        if mine_count == 3:
            score += 22
        if opp_count == 3:
            score -= 22
        score += 3 * (min(_mobility(mine, opp), 16) - min(_mobility(opp, mine), 16))
    empties = ALL_MASK & ~(mine | opp)
    for point in _bit_indices(empties):
        bit = 1 << point
        mine_threats = _mill_masks_through(mine | bit, point)
        if mine_threats:
            score += 14 * len(mine_threats)
        opp_threats = _mill_masks_through(opp | bit, point)
        if opp_threats:
            score -= 16 * len(opp_threats)
    return score


def _negamax(searcher, state, depth, alpha, beta, ply):
    searcher.tick()
    mine, opp, up_me, up_opp, must_remove, quiet = state
    mine_total = _popcount(mine) + up_me
    opp_total = _popcount(opp) + up_opp
    if mine_total < 3:
        return -WIN_SCORE + ply
    if opp_total < 3:
        return WIN_SCORE - ply
    if not must_remove and quiet >= QUIET_LIMIT:
        return 0
    if depth <= 0 and not must_remove:
        return _evaluate(state)
    actions = _search_actions(state)
    if not actions:
        return -WIN_SCORE + ply
    scored = _score_actions(state, actions)
    scored.sort(key=lambda item: -item[0])
    best = -_INF
    for _, code in scored:
        child, same_side = _search_apply(state, code)
        if same_side:
            value = _negamax(searcher, child, depth - 1, alpha, beta, ply + 1)
        else:
            value = -_negamax(searcher, child, depth - 1, -beta, -alpha, ply + 1)
        if value > best:
            best = value
        if best > alpha:
            alpha = best
        if alpha >= beta:
            break
    return best


def choose_action(points, stage=None, unplaced=None, next_name="human", must_remove=False, *,
                  quiet_moves=0, move_count=0, time_limit=AI_TIME_LIMIT,
                  node_limit=AI_NODE_LIMIT, max_depth=AI_MAX_DEPTH, rng=None, avoid_points=None):
    """Pick a legal action dict for the side to move, or ``None``.

    Pure with respect to its arguments (copies).  The result is always one of
    :func:`_derive`'s ``legal`` entries.  Time/node bounded by the arguments.
    ``avoid_points`` lets the caller de-prioritise (really: skip when any
    alternative exists) placements on those points; ``ai_turn`` uses it so the
    companion does not immediately refill the hole the human just captured.
    """
    derived = _derive(points, stage, unplaced, next_name, must_remove,
                      quiet_moves=quiet_moves, move_count=move_count)
    legal = derived["legal"]
    if not legal or derived["finished"]:
        return None
    avoid = {p for p in (avoid_points or ()) if type(p) is int and 0 <= p < POINT_COUNT}
    if avoid:
        filtered = [item for item in legal
                    if not (item["action"] == "place" and item["point"] in avoid)]
        if filtered:
            legal = filtered
    if len(legal) == 1:
        return dict(legal[0])
    state = _state_from_derived(derived)
    code_map = {}
    for item in legal:
        code_map.setdefault(_code_of(item), item)
    scored = _score_actions(state, list(code_map))
    if rng is not None and hasattr(rng, "random"):
        try:
            scored.sort(key=lambda item: (-item[0], rng.random()))
        except Exception:  # pragma: no cover - exotic rng stand-ins
            scored.sort(key=lambda item: -item[0])
    else:
        scored.sort(key=lambda item: -item[0])
    ordered = [code for _, code in scored]
    best_code = ordered[0]
    budget = max(0.02, float(time_limit if time_limit is not None else AI_TIME_LIMIT))
    searcher = _Search(time.monotonic() + budget, node_limit)
    depth_cap = max(1, int(max_depth or AI_MAX_DEPTH))
    try:
        for depth in range(1, depth_cap + 1):
            alpha = -_INF
            best_val = -_INF
            best_at = None
            for code in ordered:
                child, same_side = _search_apply(state, code)
                if same_side:
                    value = _negamax(searcher, child, depth - 1, alpha, _INF, 1)
                else:
                    value = -_negamax(searcher, child, depth - 1, -_INF, -alpha, 1)
                if value > best_val:
                    best_val = value
                    best_at = code
                if value > alpha:
                    alpha = value
                if best_val >= WIN_SCORE - 100:
                    break
            if best_at is not None:
                best_code = best_at
                ordered = [best_code] + [code for code in ordered if code != best_code]
            if best_val >= WIN_SCORE - 100 or best_val <= -WIN_SCORE + 100:
                break
            if searcher.nodes > searcher.node_limit:
                break
    except _SearchAbort:
        pass
    result = code_map.get(best_code)
    return dict(result if result is not None else legal[0])


def _fallback_action(derived):
    """Cheap deterministic fallback that never needs the search."""
    legal = derived["legal"]
    if not legal:
        return None
    if len(legal) == 1:
        return dict(legal[0])
    state = _state_from_derived(derived)
    scored = _score_actions(state, [_code_of(action) for action in legal])
    scored.sort(key=lambda item: -item[0])
    best_code = scored[0][1]
    for action in legal:
        if _code_of(action) == best_code:
            return dict(action)
    return dict(legal[0])


# ---------------------------------------------------------------------------
# Adapters between public payloads and the rule engine
# ---------------------------------------------------------------------------
def _match_legal(derived, payload):
    """Return the canonical legal action matching a parsed/minimal payload."""
    if not isinstance(payload, dict):
        return None
    action = payload.get("action")
    for item in derived["legal"]:
        if item["action"] != action:
            continue
        if action == "move":
            if item["from"] == payload.get("from") and item["to"] == payload.get("to"):
                return dict(item)
        elif item["point"] == payload.get("point"):
            return dict(item)
    return None


def _set_terminal(data, outcome, reason):
    data["status"] = outcome
    data["outcome"] = outcome
    data["finished"] = True
    data["next"] = "finished"
    data["end_reason"] = reason
    data["must_remove"] = False


def _normalize_data(data):
    """Complete, canonical data dict (fresh copies); never mutates ``data``."""
    derived = _derive_state(data)
    source = data if isinstance(data, dict) else {}
    recent = []
    raw_recent = source.get("recent_actions")
    if isinstance(raw_recent, list):
        for item in raw_recent[-RECENT_LIMIT:]:
            cleaned = _clean_action(item)
            if cleaned is not None:
                recent.append(cleaned)
    last = _clean_action(source.get("last_action"))
    if last is None and recent:
        last = dict(recent[-1])
    mills_made = {"human": 0, "ai": 0}
    raw_made = source.get("mills_made")
    if isinstance(raw_made, dict):
        for key in ("human", "ai"):
            value = raw_made.get(key)
            if type(value) is int and value >= 0:
                mills_made[key] = min(value, 100000)
    out = {
        "points": list(derived["points"]),
        "stage": derived["stage"],
        "next": derived["next"],
        "must_remove": derived["must_remove"],
        "unplaced": dict(derived["unplaced"]),
        "move_count": derived["move_count"],
        "quiet_moves": derived["quiet_moves"],
        "quiet_limit": QUIET_LIMIT,
        "last_action": last,
        "recent_actions": recent,
        "status": derived["status"],
        "outcome": derived["outcome"],
        "finished": derived["finished"],
        "end_reason": derived["end_reason"],
        "mill_count": dict(derived["mill_count"]),
        "mills_made": mills_made,
    }
    if _is_pvp(source):
        out["pvp"] = True
        out["seat_names"] = _seat_names(source)
    return out


def _apply_action(data, action):
    """Apply a validated canonical action to canonical ``data`` in place.

    Returns the public action record.  The turn switch, mill detection, forced
    removal, quiet-move counter and terminal flags are all computed here from
    the resulting board (never from client input).
    """
    side_name = data["next"]
    side = SIDE_PIECES[side_name]
    seat = side - 1
    other = ZHU if side == QING else QING
    opp_name = "ai" if side_name == "human" else "human"
    points = data["points"]
    act = action["action"]
    record = {"action": act, "seat": seat, "piece": side}
    formed = []
    if act == "place":
        point = action["point"]
        points[point] = side
        data["unplaced"][side_name] = max(0, int(data["unplaced"][side_name]) - 1)
        record["point"] = point
    elif act == "move":
        frm, to = action["from"], action["to"]
        points[frm] = EMPTY
        points[to] = side
        record["from"] = frm
        record["to"] = to
    elif act == "remove":
        point = action["point"]
        points[point] = EMPTY
        record["point"] = point
        record["removed"] = other
        record["removed_seat"] = 1 - seat
        data["quiet_moves"] = 0
    data["move_count"] = int(data.get("move_count", 0)) + 1
    if act == "move":
        data["quiet_moves"] = min(QUIET_LIMIT, int(data.get("quiet_moves", 0)) + 1)
    if act in ("place", "move"):
        dest = action["point"] if act == "place" else action["to"]
        formed = [line for line in MILLS if dest in line and all(points[p] == side for p in line)]
        if formed:
            made = data.setdefault("mills_made", {"human": 0, "ai": 0})
            made[side_name] = int(made.get(side_name, 0)) + len(formed)
    data["stage"] = "moving" if (data["unplaced"]["human"] == 0 and data["unplaced"]["ai"] == 0) else "placing"
    opp_on_board = sum(1 for value in points if value == other)
    if act in ("place", "move") and formed and opp_on_board > 0:
        data["must_remove"] = True
        data["next"] = side_name
    else:
        data["must_remove"] = False
        data["next"] = opp_name
    recent = data.get("recent_actions")
    cleaned = []
    if isinstance(recent, list):
        for item in recent[-(RECENT_LIMIT - 1):]:
            safe = _clean_action(item)
            if safe is not None:
                cleaned.append(safe)
    cleaned.append(dict(record))
    data["recent_actions"] = cleaned[-RECENT_LIMIT:]
    data["last_action"] = dict(record)
    derived = _derive_state(data)
    data["mill_count"] = dict(derived["mill_count"])
    data["stage"] = derived["stage"]
    data["quiet_moves"] = derived["quiet_moves"]
    if derived["finished"]:
        _set_terminal(data, derived["status"], derived["end_reason"])
    else:
        data["next"] = derived["next"]
        data["must_remove"] = derived["must_remove"]
    return record


# ---------------------------------------------------------------------------
# The game
# ---------------------------------------------------------------------------
class NineMorrisGame(Game):
    companion_speech = False
    player_roles = {
        "human": "用户玩家执青子（先手，席 0）",
        "ai": "你，AI 伙伴执朱子（后手，席 1）",
    }
    name = "九子棋"
    short_name = "九子棋"
    aliases = {
        "nine_morris", "nine men's morris", "nine mens morris", "nine-morris",
        "morris", "nine men morris", "九子棋", "九子莫里斯", "磨坊棋", "成三棋",
    }
    description = "落子成三，提走一子；九子归位后沿线路步步为营。"
    icon = "子"
    category = BOARD_GAMES
    duration = "5–10 分钟"
    web_script = "games/nine-morris.js"
    quick_messages = (
        ("这步怎么样？", "你觉得我刚才这一步怎么样？"),
        ("教我想想", "能教我怎么看眼前的九子棋局面吗？先聊思路，别替我落子。"),
        ("别放水哦", "认真一点，别故意让我，我想好好下一局。"),
        ("九子棋小课堂", "用几句话讲讲九子棋的成三提子、禁提成三子和三子飞子的规则吧。"),
    )

    SEARCH_DEPTH = AI_MAX_DEPTH
    NODE_LIMIT = AI_NODE_LIMIT
    TIME_LIMIT = AI_TIME_LIMIT
    REMOVE_TIME_LIMIT = AI_REMOVE_TIME_LIMIT
    AI_DELAY = AI_DELAY

    # ------------------------------------------------------------------- pvp
    @staticmethod
    def _is_pvp(data):
        return _is_pvp(data)

    @classmethod
    def _seat_names(cls, data):
        return _seat_names(data)

    # -------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        data = {
            "points": [EMPTY] * POINT_COUNT,
            "stage": "placing",
            "next": "human",
            "must_remove": False,
            "unplaced": {"human": STONES, "ai": STONES},
            "move_count": 0,
            "quiet_moves": 0,
            "quiet_limit": QUIET_LIMIT,
            "last_action": None,
            "recent_actions": [],
            "status": "playing",
            "outcome": "",
            "finished": False,
            "end_reason": "",
            "mill_count": {"human": 0, "ai": 0},
            "mills_made": {"human": 0, "ai": 0},
        }
        if isinstance(config, dict) and config.get("pvp"):
            names = _clean_seat_names(config.get("seat_names"))
            data["pvp"] = True
            data["seat_names"] = [names[0] or "玩家 1", names[1] or "玩家 2"]
        return data

    def restart(self, config, rng, previous_view):
        """Fresh empty board; the PvP marker and both names survive a rematch."""
        data = self.start(config, rng)
        previous = previous_view if isinstance(previous_view, dict) else {}
        config_names = _clean_seat_names(config.get("seat_names") if isinstance(config, dict) else None)
        previous_names = _clean_seat_names(previous.get("seat_names"))
        if data.get("pvp"):
            if not any(config_names) and any(previous_names):
                data["seat_names"] = [previous_names[0] or "玩家 1", previous_names[1] or "玩家 2"]
        elif previous.get("pvp"):
            data["pvp"] = True
            data["seat_names"] = [previous_names[0] or "玩家 1", previous_names[1] or "玩家 2"]
        return data

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "认输"}

    # ------------------------------------------------------------------- text
    def _actor_word(self, data, side):
        if self._is_pvp(data):
            return self._seat_names(data)[side - 1]
        return "你" if side == QING else "我"

    def opening(self, data):
        rules = (
            "双方各 9 枚棋子，青子先手：先在落子阶段轮流把 9 枚棋子放到任意空点，"
            "只要新落点凑成一条三连（成三），就立刻提走对方一子——但对方已成三的棋子不能提，"
            "除非对方在盘所有棋子都在成三中。双方 9 子放完后进入行棋阶段，每步沿线路走到相邻空点；"
            "在盘恰剩 3 枚时可以任意飞子。对方在盘加待放不足 3 子，或行棋阶段无子可动，就输了；"
            "行棋阶段连续 40 手没有提子则和棋。"
        )
        if self._is_pvp(data):
            first, second = self._seat_names(data)
            return Turn(
                f"双人九子棋开始：{first} 执青子（先手、席 0），{second} 执朱子（后手、席 1）。"
                + rules + f"{first}，请先落子。",
                generated=True,
            )
        return Turn("来下九子棋吧！你执青子先手，我执朱子后手。" + rules + "你先请。", generated=True)

    def instructions(self, data):
        rules = (
            "九子棋（Nine Men's Morris）：7×7 棋盘上 24 个点，三层方环与 4 条辐条相连，点号 0–23 按行优先顺序见坐标表。"
            "青子（1）先手，朱子（2）后手，双方各 9 枚棋子。"
            "【落子阶段】轮流把己方一枚未落子的棋子放到任意空点，不能移动已有棋子；双方 9 子全部放完后进入行棋阶段。"
            "【成三与提子】每次落子或移动后，若新落点让己方在任意一条三连线（磨坊）上凑齐 3 子，"
            "必须立刻提走对方 1 枚棋子（独立的一步，提完才换手；同时成两条三线也只提 1 子）。"
            "不能提对方已成三的棋子，除非对方所有在盘棋子都处在成三中；若对方在盘无子，则无需提子，直接换手。"
            "【行棋阶段】每步把一枚己方棋子沿线路移到相邻空点；若己方在盘恰剩 3 枚棋子，可以任意“飞”到任何空点。"
            "【胜负】对方在盘+未放总子数不足 3 枚，或对方在行棋阶段无合法移动（无子可动），己方获胜；认输则对方胜。"
            "【和棋】行棋阶段连续 40 手移动（双方合计）没有提子则和棋；提子后计数清零，提子动作本身不计入；落子阶段不计。"
            "操作：落子阶段点发亮的空点落子；行棋阶段先点自己的棋子选中，再点发亮的目标空点；提子时点带警示环的对方棋子。"
            "也可用键盘 Tab/方向键在可操作点间移动，Enter 或空格执行，Esc 取消选中。"
        )
        if self._is_pvp(data):
            first, second = self._seat_names(data)
            head = f"双人对战：{first} 执青子（先手、席 0），{second} 执朱子（后手、席 1）。"
        else:
            head = "你执青子（先手），伙伴执朱子（后手）。"
        return head + rules + self._situation_sentence(data)

    def _situation_sentence(self, data):
        if not isinstance(data, dict) or not _points_ok(data.get("points")):
            return ""
        d = _derive_state(data)
        if d["finished"]:
            return "当前这局已经结束。"
        pvp = self._is_pvp(data)
        side = QING if d["next"] == "human" else ZHU
        actor = self._seat_names(data)[side - 1] if pvp else ("你" if side == QING else "伙伴")
        if d["must_remove"]:
            return (f"当前 {d['move_count']} 手，{actor}成三待提子："
                    f"可从第 {'、'.join(str(p) for p in d['removable'])} 点中提走对方一枚。")
        if d["stage"] == "placing":
            return (f"当前 {d['move_count']} 手，落子阶段，轮到{actor}："
                    f"青方待放 {d['unplaced']['human']} 子，朱方待放 {d['unplaced']['ai']} 子。")
        fly = "；三子飞子中" if d["flying"][d["next"]] else ""
        return (f"当前 {d['move_count']} 手，行棋阶段，轮到{actor}："
                f"青方在盘 {d['on_board']['human']} 子、朱方在盘 {d['on_board']['ai']} 子{fly}。")

    # ---------------------------------------------------------------- parsing
    @staticmethod
    def parse_action(text):
        """Normalise one submitted payload; ``None`` when malformed.

        ``{"action":"place","point":p}``, ``{"action":"move","from":a,"to":b}``
        (``point`` accepted as the destination), and ``{"action":"remove",
        "point":p}``.  ``point`` is a strict integer 0..23.  JSON strings are
        accepted as a convenience.
        """
        if isinstance(text, dict):
            raw = text
        elif isinstance(text, str):
            try:
                raw = json.loads(text)
            except (TypeError, ValueError):
                return None
        else:
            return None
        if not isinstance(raw, dict):
            return None
        action = raw.get("action")
        if not isinstance(action, str):
            return None
        action = action.strip().lower()
        if action == "place":
            point = _payload_index(raw.get("point"))
            if point is None:
                return None
            return {"action": "place", "point": point}
        if action == "remove":
            point = _payload_index(raw.get("point"))
            if point is None:
                return None
            return {"action": "remove", "point": point}
        if action == "move":
            frm = _payload_index(raw.get("from"))
            to = _payload_index(raw.get("to"))
            if to is None:
                to = _payload_index(raw.get("point"))
            if frm is None or to is None:
                return None
            return {"action": "move", "from": frm, "to": to}
        return None

    # --------------------------------------------------------------- notices
    def _illegal_notice(self, derived, parsed, side_name):
        pvp = self._is_pvp(derived) if isinstance(derived, dict) else False
        points = derived["points"]
        stage = derived["stage"]
        side = SIDE_PIECES[next_name] if (next_name := side_name) in SIDE_PIECES else QING
        other = ZHU if side == QING else QING
        side_color = "青子" if side == QING else "朱子"
        opp_color = "朱子" if side == QING else "青子"
        action = parsed["action"]
        if action == "remove":
            if not derived["must_remove"]:
                return "现在没有需要提走的棋子，按提示正常落子或行棋就好。"
            point = parsed["point"]
            if points[point] != other:
                return f"第 {point} 点没有可以提走的{opp_color}，请点一枚带警示环的对方棋子。"
            if point not in derived["removable"]:
                return (f"第 {point} 点的{opp_color}正在成三，不能提走；"
                        f"请改提不在三连里的{opp_color}（只有当对方全部在盘棋子都成三时才能任意提）。")
            return "这一手暂时不能提这枚棋子，请点一枚带警示环的对方棋子。"
        if derived["must_remove"]:
            verb = "落子" if action == "place" else "移动"
            return f"成三了！这一手必须先提走对方一枚{opp_color}，不能再{verb}。"
        if action == "place":
            if stage == "moving":
                return "九枚棋子都已放完，现在进入行棋阶段，只能沿线路移动棋子。"
            point = parsed["point"]
            if points[point] != EMPTY:
                return f"第 {point} 点已经有棋子了，换一个空点吧。"
            if derived["unplaced"][side_name] <= 0:
                return f"你的九枚{side_color}已经放完了，不能再继续落子。"
            return f"第 {point} 点现在不能落子，点一枚发亮的空点试试。"
        if action == "move":
            frm, to = parsed["from"], parsed["to"]
            if stage == "placing":
                return "现在还在落子阶段，九枚棋子放完之前不能移动棋子。"
            if points[frm] != side:
                if points[frm] == EMPTY:
                    return f"第 {frm} 点是空位，没有你的{side_color}可以移动。"
                return f"第 {frm} 点不是你的{side_color}，不能移动对方的棋子。"
            if frm == to:
                return "起点和终点是同一个点，请选一个相邻的空点。"
            if points[to] != EMPTY:
                return f"第 {to} 点已经有棋子了，只能移到空点。"
            if not derived["flying"][side_name] and to not in NEIGHBORS[frm]:
                return (f"第 {frm} 点与第 {to} 点不相邻；只有己方在盘恰剩三枚棋子时才能任意飞子。")
            return "这一步现在不能这样走，请选己方棋子再点发亮的目标空点。"
        return "这一步没看懂：落子用 place，移动用 move(from→to)，提子用 remove。"

    def _illegal_default(self):
        return (
            '这一步没看懂。落子用 {"action":"place","point":p}；行棋用 '
            '{"action":"move","from":a,"to":b}；提子用 {"action":"remove","point":p}，'
            "点号 0–23 为整数。"
        )

    # ------------------------------------------------------------------ advance
    def advance(self, data, text, rng):
        """Apply one legal submitted action.  Illegal input never mutates state."""
        if not isinstance(data, dict) or not _points_ok(data.get("points")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", generated=True)
        derived = _derive_state(data)
        if derived["finished"]:
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。",
                        "relaxed", True, derived["outcome"], generated=True)
        pvp = self._is_pvp(data)
        side_name = derived["next"]
        if not pvp and side_name != "human":
            return Turn("等我走完这一手，就轮到你了。", generated=True)
        parsed = self.parse_action(text)
        if parsed is None:
            return Turn(self._illegal_default(), generated=True)
        action = _match_legal(derived, parsed)
        if action is None:
            notice = self._illegal_notice(derived, parsed, side_name)
            derived_for_notice = dict(derived, pvp=pvp)
            if parsed["action"] == "remove" and not derived["must_remove"]:
                notice = self._illegal_notice(derived_for_notice, parsed, side_name)
            else:
                notice = self._illegal_notice(derived_for_notice, parsed, side_name)
            return Turn(notice, generated=True)
        work = _normalize_data(data)
        record = _apply_action(work, action)
        data.clear()
        data.update(work)
        finished = bool(data.get("finished"))
        outcome = data.get("outcome", "") if finished else ""
        return Turn(self._compose_turn_text(data, [record]), "playful", finished, outcome, generated=True)

    # ---------------------------------------------------------------------- AI
    def ai_delay(self, data):
        if not isinstance(data, dict) or self._is_pvp(data):
            return None
        if not _points_ok(data.get("points")):
            return None
        derived = _derive_state(data)
        if derived["finished"] or derived["next"] != "ai":
            return None
        return self.AI_DELAY

    def _seed_from_rng(self, rng):
        if rng is not None and hasattr(rng, "randrange"):
            try:
                return rng.randrange(1 << 30)
            except Exception:  # pragma: no cover - exotic rng stand-ins
                return None
        return None

    @staticmethod
    def _position_seed(points, move_count, must_remove):
        """Stable per-position seed: the same board always gets the same tie-break.

        This keeps the companion's replies reproducible across page reloads and
        QA runs (a given fixture never randomly flips between equal moves).
        """
        seed = 0x9E3779B9
        for index, value in enumerate(points):
            seed = (seed * 33 + value * (index + 3)) & 0x7FFFFFFF
        seed = (seed ^ (int(move_count or 0) * 7919) ^ (104729 if must_remove else 0)) & 0x7FFFFFFF
        return seed

    @staticmethod
    def _avoid_points(data, derived):
        """When placing right after the human's removal, do not refill that hole.

        A small stylistic heuristic (not a rule): the companion prefers to build
        elsewhere instead of putting its stone straight back where the human
        just captured.  The search still evaluates every other legal move.
        """
        if derived["stage"] != "placing" or derived["must_remove"]:
            return ()
        last = data.get("last_action") if isinstance(data, dict) else None
        if not isinstance(last, dict):
            recent = data.get("recent_actions") if isinstance(data, dict) else None
            if isinstance(recent, list) and recent:
                last = recent[-1]
        if (isinstance(last, dict) and last.get("action") == "remove"
                and last.get("seat") == 0 and type(last.get("point")) is int):
            point = last["point"]
            if 0 <= point < POINT_COUNT:
                return (point,)
        return ()

    async def ai_turn(self, data, rng, speak):
        """Play the companion's complete turn (move + forced removal) for Zhu."""
        if not isinstance(data, dict) or not _points_ok(data.get("points")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", generated=True)
        if self._is_pvp(data):
            return Turn("双人对战由两位玩家轮流落子，不需要自动代走。", generated=True)
        derived = _derive_state(data)
        if derived["finished"]:
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。",
                        "relaxed", True, derived["outcome"], generated=True)
        if derived["next"] != "ai":
            return Turn("轮到你了：点发亮的空点落子，或在行棋阶段先选自己的棋子。", generated=True)
        work = _normalize_data(data)
        if rng is None or not hasattr(rng, "randrange"):
            seed = self._seed_from_rng(rng)
        else:
            # Reproducible replies: a position always gets the same tie-break.
            seed = self._position_seed(work["points"], work["move_count"], work["must_remove"])
        records = []
        for _round in range(4):
            current = _derive_state(work)
            if current["finished"] or current["next"] != "ai":
                break
            legal = current["legal"]
            if not legal:
                break
            avoid = self._avoid_points(work, current)
            candidates = [item for item in legal
                          if not (avoid and item["action"] == "place" and item["point"] in avoid)]
            if not candidates:
                candidates = legal
            budget = self.REMOVE_TIME_LIMIT if current["must_remove"] else self.TIME_LIMIT
            picked = None
            try:
                picked = await asyncio.to_thread(
                    choose_action, current["points"], current["stage"], current["unplaced"],
                    current["next"], current["must_remove"],
                    quiet_moves=current["quiet_moves"], move_count=current["move_count"],
                    time_limit=budget, node_limit=self.NODE_LIMIT, max_depth=self.SEARCH_DEPTH,
                    rng=None if seed is None else random.Random((seed + 7919 * len(records)) & 0x7FFFFFFF),
                    avoid_points=avoid,
                )
            except Exception:  # pragma: no cover - a search bug must never trap the room
                picked = None
            action = _match_legal(current, picked) if isinstance(picked, dict) else None
            if action is not None and avoid and action["action"] == "place" and action["point"] in avoid:
                action = None
            if action is None:
                fallback_view = dict(current)
                fallback_view["legal"] = candidates
                action = _fallback_action(fallback_view)
            if action is None:
                break
            records.append(_apply_action(work, action))
        data.clear()
        data.update(work)
        if not records:
            return Turn("伙伴这一手暂时没想出来，请再试一次。", "relaxed", generated=True)
        finished = bool(data.get("finished"))
        outcome = data.get("outcome", "") if finished else ""
        return Turn(self._compose_turn_text(data, records), "playful", finished, outcome, generated=True)

    # -------------------------------------------------------------------- hint
    def _hint_reason(self, derived, action, side):
        points = list(derived["points"])
        other = ZHU if side == QING else QING
        mine_before = _mask_of(points, side)
        if action["action"] == "place":
            dest = action["point"]
            points[dest] = side
            verb = "落"
        else:
            dest = action["to"]
            points[action["from"]] = EMPTY
            points[dest] = side
            verb = "走"
        formed = _mill_masks_through(_mask_of(points, side), dest)
        if formed:
            if len(formed) == 1:
                return f"这一步{verb}下就成三，可以马上提走对手一子！"
            return f"这一步同时凑成 {len(formed)} 条三连，但只提一子，挑最能破势的那枚。"
        before_threats = _threat_points(_mask_of(derived["points"], other), mine_before)
        after_threats = _threat_points(_mask_of(points, other), _mask_of(points, side))
        if before_threats & ~after_threats:
            return f"它堵住了对手在{_point_short(dest)}成三的要路。"
        if action["action"] == "move" and derived["flying"]["human" if side == QING else "ai"]:
            return "己方正好三子，可以飞子到任意空点，重新布势。"
        return "兼顾成三潜力和机动性，也让自己的棋子保持联络。"

    def _remove_reason(self, derived, point, side):
        other = ZHU if side == QING else QING
        other_name = "ai" if other == ZHU else "human"
        opp_color = "朱子" if other == ZHU else "青子"
        if derived["total_pieces"][other_name] <= 3:
            return f"提走它，对方在盘与待放的{opp_color}就只剩两枚，这局立刻拿下！"
        opp_mask = _mask_of(derived["points"], other)
        own_mask = _mask_of(derived["points"], side)
        broken = 0
        for line_mask in MILL_MASKS_BY_POINT[point]:
            if _popcount(opp_mask & line_mask) == 2 and _popcount(own_mask & line_mask) == 0:
                broken += 1
        if broken:
            return f"它在对方 {broken} 条潜成三的线路上，提走最能拆掉对方的成三势头。"
        if point in set(derived["mill_points_by_side"][other_name]):
            return "对方所有在盘棋子都在成三中，按规则可以任意提走一子；挑最碍事的那枚。"
        return "挑一枚位置关键、最能削弱对方机动性的棋子。"

    def hint(self, data):
        """Read-only suggestion for the side to move (never mutates ``data``)."""
        if not isinstance(data, dict) or not _points_ok(data.get("points")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", generated=True)
        derived = _derive_state(data)
        if derived["finished"]:
            return Turn("这一局已经结束了，想继续可以点“再来一局”。", "relaxed", generated=True)
        pvp = self._is_pvp(data)
        side_name = derived["next"]
        if not pvp and side_name != "human":
            return Turn("等我把这一手走好，再给你提示。", generated=True)
        side = SIDE_PIECES[side_name]
        picked = choose_action(
            derived["points"], derived["stage"], derived["unplaced"], side_name,
            derived["must_remove"], quiet_moves=derived["quiet_moves"],
            move_count=derived["move_count"],
            time_limit=min(HINT_TIME_LIMIT, self.TIME_LIMIT),
            node_limit=min(HINT_NODE_LIMIT, self.NODE_LIMIT),
            max_depth=min(HINT_MAX_DEPTH, self.SEARCH_DEPTH),
        )
        action = _match_legal(derived, picked) if isinstance(picked, dict) else None
        if action is None:
            action = _fallback_action(derived)
        if action is None:
            return Turn("现在没有可以走的棋了。", "relaxed", generated=True)
        prefix = f"提示：{self._seat_names(data)[side - 1]}，" if pvp else "提示："
        color = "青子" if side == QING else "朱子"
        if derived["must_remove"]:
            point = action["point"]
            opp_color = "朱子" if side == QING else "青子"
            sentence = f"{prefix}成三了，建议提走{_point_text(point)}的{opp_color}。"
            return Turn(sentence + self._remove_reason(derived, point, side), generated=True)
        if action["action"] == "place":
            sentence = f"{prefix}建议把{color}落在{_point_text(action['point'])}。"
        else:
            sentence = (f"{prefix}建议把{color}从{_point_text(action['from'])}移到"
                        f"{_point_text(action['to'])}"
                        + ("（三子飞子，可落任意空点）" if derived["flying"][side_name] else "")
                        + "。")
        return Turn(sentence + self._hint_reason(derived, action, side), generated=True)

    # ------------------------------------------------------------------ concede
    def concede(self, data):
        """Solo/party: the human side resigns (loss).  PvP: the side to move resigns."""
        if not isinstance(data, dict) or not _points_ok(data.get("points")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", generated=True)
        derived = _derive_state(data)
        pvp = self._is_pvp(data)
        if derived["finished"]:
            existing = derived["outcome"] or derived["status"]
            if pvp:
                return Turn("这一局已经结束了，结果不再更改；想再战可以点“再来一局”。",
                            "relaxed", True, existing, generated=True)
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。",
                        "relaxed", True, existing, generated=True)
        work = _normalize_data(data)
        moves = work["move_count"]
        names = self._seat_names(work)
        if pvp:
            side_name = work["next"]
            loser_side = QING if side_name == "human" else ZHU
            outcome = "bot_won" if loser_side == QING else "user_won"
            _set_terminal(work, outcome, "resigned")
            winner_side = ZHU if loser_side == QING else QING
            loser = names[loser_side - 1]
            winner = names[winner_side - 1]
            tail = f"已经下了 {moves} 手。" if moves else "棋盘才刚摆好，还没落子呢。"
            text = (f"{loser}认输了，这局由{winner}（{'青方' if winner_side == QING else '朱方'}）拿下。"
                    + tail + "点“再来一局”可以重新开始。")
        else:
            _set_terminal(work, "bot_won", "resigned")
            tail = f"已经下了 {moves} 手。" if moves else "棋盘才刚摆好，还没落子呢。"
            text = ("好，这一局算你认输，我收下这一胜。" + tail
                    + "想再玩时点“再来一局”，我们重新摆一盘。")
        data.clear()
        data.update(work)
        return Turn(text, "relaxed", True, work["outcome"], generated=True)

    def abandon(self, data):
        """Shell 放弃本局 / idle expiry: stop the view without a win or loss."""
        if not isinstance(data, dict) or not _points_ok(data.get("points")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", True, "stopped", generated=True)
        derived = _derive_state(data)
        if derived["finished"]:
            existing = derived["outcome"] or derived["status"]
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。",
                        "relaxed", True, existing, generated=True)
        work = _normalize_data(data)
        _set_terminal(work, "stopped", "abandoned")
        data.clear()
        data.update(work)
        return Turn("这局已放弃，未计入胜负。想再玩时点“再来一局”。",
                    "relaxed", True, "stopped", generated=True)

    # -------------------------------------------------------------- projection
    def describe_action(self, data, text):
        """Human-readable activity line for the shared conversation transcript."""
        source = data if isinstance(data, dict) else {}
        pvp = bool(source.get("pvp"))
        side_name = source.get("next") if source.get("next") in SIDES else "human"
        side = SIDE_PIECES[side_name]
        actor = self._seat_names(source)[side - 1] if pvp else ("你" if side == QING else "我")
        color = "青子" if side == QING else "朱子"
        parsed = self.parse_action(text)
        if parsed is None:
            return f"{actor}想走一步（这一步的输入没能看懂）"
        if parsed["action"] == "place":
            base = f"{actor}想把{color}落在{_point_text(parsed['point'])}"
        elif parsed["action"] == "move":
            base = (f"{actor}想把{color}从{_point_text(parsed['from'])}"
                    f"移到{_point_text(parsed['to'])}")
        else:
            base = f"{actor}想提走{_point_text(parsed['point'])}的{'朱子' if side == QING else '青子'}"
        if _points_ok(source.get("points")):
            points = source["points"]
            if parsed["action"] == "place" and points[parsed["point"]] != EMPTY:
                base += "（那一格已经有棋子了）"
            if parsed["action"] == "move":
                if points[parsed["from"]] != side:
                    base += "（起点不是己方棋子）"
                elif points[parsed["to"]] != EMPTY:
                    base += "（终点已经有棋子了）"
        return base

    def _last_event(self, source, derived, last):
        status = derived["status"]
        reason = derived["end_reason"]
        pvp = self._is_pvp(source)
        names = self._seat_names(source)

        def name(side):
            return names[side - 1] if pvp else ("你" if side == QING else "伙伴")

        if status == "stopped" or reason == "abandoned":
            return "这局已放弃，未计入胜负。"
        if status == "draw" or reason == "move_limit":
            return "行棋阶段连续 40 手没有提子，双方和棋。"
        if status in ("user_won", "bot_won"):
            winner_side = QING if status == "user_won" else ZHU
            loser_side = ZHU if winner_side == QING else QING
            if reason == "resigned":
                if pvp:
                    return (f"{name(loser_side)}（{'青方' if loser_side == QING else '朱方'}）认输，"
                            f"{name(winner_side)}收下这局。")
                return "你认输了，这一局由伙伴收下。"
            if reason == "fewer_than_three":
                return (f"{'朱方' if loser_side == ZHU else '青方'}在盘与待放的棋子不足三枚，"
                        f"{name(winner_side)}获胜。")
            if reason == "no_moves":
                return (f"{'朱方' if loser_side == ZHU else '青方'}在行棋阶段无子可动，"
                        f"{name(winner_side)}获胜。")
            return f"{name(winner_side)}获胜。"
        if last is None:
            return "新局开始，青方先手落子。"
        act = last["action"]
        side = last["piece"]
        color = "青子" if side == QING else "朱子"
        if act == "place":
            text = f"{color}落在第 {last['point']} 点"
        elif act == "move":
            text = f"{color}从第 {last['from']} 点走到第 {last['to']} 点"
        else:
            removed = last.get("removed", 3 - side)
            text = f"提走第 {last['point']} 点的{'朱子' if removed == ZHU else '青子'}"
        if derived["must_remove"] and act in ("place", "move"):
            text += "，成三待提子"
        return text + "。"

    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe fields; every value is a fresh copy.

        ``viewer`` is accepted for the shared Game interface; this game has no
        hidden information, and PvP outcomes keep the seat-0 convention for the
        shell to mirror.
        """
        source = data if isinstance(data, dict) else {}
        derived = _derive_state(source)
        mill_sides = derived["mills"]
        recent = []
        raw_recent = source.get("recent_actions")
        if isinstance(raw_recent, list):
            for item in raw_recent[-RECENT_LIMIT:]:
                cleaned = _clean_action(item)
                if cleaned is not None:
                    recent.append(cleaned)
        last = _clean_action(source.get("last_action"))
        if last is None and recent:
            last = dict(recent[-1])
        mills_made = {"human": 0, "ai": 0}
        raw_made = source.get("mills_made")
        if isinstance(raw_made, dict):
            for key in ("human", "ai"):
                value = raw_made.get(key)
                if type(value) is int and value >= 0:
                    mills_made[key] = min(value, 100000)
        pvp = _is_pvp(source)
        seat_names = self._seat_names(source) if pvp else ["你", "伙伴"]
        points = list(derived["points"])
        legal = [dict(action) for action in derived["legal"]]
        return {
            "game_name": self.name,
            "points": points,
            "stage": derived["stage"],
            "next": derived["next"],
            "must_remove": derived["must_remove"],
            "removable": list(derived["removable"]),
            "legal": legal,
            "legal_moves": [dict(action) for action in legal],
            "mills": {"human": [list(line) for line in mill_sides["human"]],
                      "ai": [list(line) for line in mill_sides["ai"]]},
            "mill_points": list(derived["mill_points"]),
            "mill_points_by_side": {key: list(value) for key, value in derived["mill_points_by_side"].items()},
            "mill_count": dict(derived["mill_count"]),
            "mills_made": mills_made,
            "unplaced": dict(derived["unplaced"]),
            "pieces_to_place": dict(derived["unplaced"]),
            "on_board": dict(derived["on_board"]),
            "pieces": dict(derived["on_board"]),
            "total_pieces": dict(derived["totals"]),
            "totals": dict(derived["totals"]),
            "flying": dict(derived["flying"]),
            "move_count": derived["move_count"],
            "quiet_moves": derived["quiet_moves"],
            "quiet_limit": derived["quiet_limit"],
            "last_action": last,
            "recent_actions": recent,
            "status": derived["status"],
            "outcome": derived["outcome"],
            "finished": derived["finished"],
            "end_reason": derived["end_reason"],
            "winner": derived["winner"],
            "pvp": pvp,
            "seat_names": seat_names,
            "rules": _RULES_BRIEF,
            "coordinates": _COORDINATES,
            "last_event": self._last_event(source, derived, last),
        }

    def scene_details(self, view):
        """Committed facts about the position, recent actions and result."""
        if not isinstance(view, dict) or not view:
            return None
        status = view.get("status") if view.get("status") in STATUSES else "playing"
        pvp = bool(view.get("pvp"))
        names = self._seat_names(view) if pvp else ["用户", "AI伙伴"]
        derived = _derive(
            view.get("points"), view.get("stage"), view.get("unplaced"), view.get("next"),
            view.get("must_remove"), quiet_moves=view.get("quiet_moves"),
            quiet_limit=view.get("quiet_limit"), status=status, end_reason=view.get("end_reason"),
            move_count=view.get("move_count", 0),
        )
        stage_label = "落子阶段" if derived["stage"] == "placing" else "行棋阶段"
        tally = (f"青方在盘 {derived['on_board']['human']} 子（待放 {derived['unplaced']['human']}）、"
                 f"朱方在盘 {derived['on_board']['ai']} 子（待放 {derived['unplaced']['ai']}），"
                 f"共 {derived['move_count']} 手，{stage_label}")
        if pvp:
            qing_name, zhu_name = names
            if status == "user_won":
                summary = f"九子棋：{tally}，{qing_name}（青方）赢下这局。"
            elif status == "bot_won":
                summary = f"九子棋：{tally}，{zhu_name}（朱方）赢下这局。"
            elif status == "draw":
                summary = f"九子棋：{tally}，双方和棋。"
            elif status == "stopped":
                summary = f"九子棋：{tally}，这局已收起，未分胜负。"
            else:
                turn_name = qing_name if derived["next"] == "human" else zhu_name
                summary = f"九子棋：{tally}，轮到{turn_name}行动。"
        else:
            if status == "user_won":
                summary = f"九子棋：{tally}，用户（青方）赢下这局。"
            elif status == "bot_won":
                summary = f"九子棋：{tally}，AI 伙伴（朱方）赢下这局。"
            elif status == "draw":
                summary = f"九子棋：{tally}，双方和棋。"
            elif status == "stopped":
                summary = f"九子棋：{tally}，这局已收起，未分胜负。"
            else:
                turn_name = "用户" if derived["next"] == "human" else "AI 伙伴"
                summary = f"九子棋：{tally}，轮到{turn_name}行动。"
        if status == "playing":
            if derived["must_remove"]:
                summary += "成三待提子：可提" + "、".join(f"第 {p} 点" for p in derived["removable"]) + "。"
            elif derived["stage"] == "moving" and derived["flying"][derived["next"]]:
                summary += "轮到的一方仅剩三子，可以飞子。"
        reason_text = {
            "fewer_than_three": "一方在盘与待放的棋子不足三枚。",
            "no_moves": "一方在行棋阶段无子可动。",
            "move_limit": "行棋阶段连续 40 手没有提子，双方和棋。",
            "resigned": "一方认输。",
            "abandoned": "这局已放弃，未计入胜负。",
        }.get(view.get("end_reason") if isinstance(view.get("end_reason"), str) else "", "")
        if reason_text and status in TERMINAL:
            summary += reason_text

        recent = []
        raw_recent = view.get("recent_actions")
        if isinstance(raw_recent, list):
            for item in raw_recent[-6:]:
                record = _clean_action(item)
                if record is None:
                    continue
                side_label = "青方" if record["seat"] == 0 else "朱方"
                label = self._record_label(record, side_label)
                recent.append({**record, "side": side_label, "label": label})
        last = None
        raw_last = view.get("last_action")
        if isinstance(raw_last, dict):
            record = _clean_action(raw_last)
            if record is not None:
                side_label = "青方" if record["seat"] == 0 else "朱方"
                last = {**record, "side": side_label, "label": self._record_label(record, side_label)}
        if last is None and recent:
            last = dict(recent[-1])

        details = {
            "summary": summary,
            "move_count": derived["move_count"],
            "stage": derived["stage"],
            "next": derived["next"],
            "status": status,
            "outcome": status if status in TERMINAL else "",
            "on_board": dict(derived["on_board"]),
            "unplaced": dict(derived["unplaced"]),
            "mills": {"human": [list(line) for line in derived["mills"]["human"]],
                      "ai": [list(line) for line in derived["mills"]["ai"]]},
            "flying": dict(derived["flying"]),
            "quiet_moves": derived["quiet_moves"],
            "recent_actions": recent,
        }
        if last is not None:
            details["last_action"] = last
            details["summary"] += f"最近一手：{last['label']}。"
        if pvp:
            details["pvp"] = True
            details["seat_names"] = list(names)
        return details

    @staticmethod
    def _record_label(record, side_label):
        if record["action"] == "place":
            return f"{side_label} 落子第 {record['point']} 点"
        if record["action"] == "move":
            return f"{side_label} 第 {record['from']} 点 → 第 {record['to']} 点"
        removed = record.get("removed", 3 - record["piece"])
        return f"{side_label} 提走第 {record['point']} 点的{'朱子' if removed == ZHU else '青子'}"

    def _compose_turn_text(self, data, records):
        """Chinese narrative of one committed advance/AI turn."""
        pvp = self._is_pvp(data)
        names = self._seat_names(data)

        def actor(side):
            return names[side - 1] if pvp else ("你" if side == QING else "我")

        def color(side):
            return "青子" if side == QING else "朱子"

        bits = []
        for index, record in enumerate(records):
            side = record["piece"]
            who = actor(side)
            mark = color(side)
            if record["action"] == "place":
                text = f"{who}把{mark}落在{_point_text(record['point'])}"
                after_remove = (index + 1 < len(records) and records[index + 1]["action"] == "remove"
                                and records[index + 1]["seat"] == record["seat"])
                if after_remove or (index + 1 == len(records) and data.get("must_remove")):
                    text += "，成三！"
                bits.append(text + "。")
            elif record["action"] == "move":
                text = (f"{who}把{mark}从{_point_text(record['from'])}"
                        f"移到{_point_text(record['to'])}")
                after_remove = (index + 1 < len(records) and records[index + 1]["action"] == "remove"
                                and records[index + 1]["seat"] == record["seat"])
                if after_remove or (index + 1 == len(records) and data.get("must_remove")):
                    text += "，成三！"
                bits.append(text + "。")
            else:
                removed = record.get("removed", 3 - side)
                bits.append(f"{who}提走{_point_text(record['point'])}的{color(removed)}。")
        text = "".join(bits)
        if data.get("finished"):
            status = data.get("status")
            reason = data.get("end_reason")
            if status == "draw":
                text += "行棋阶段连续 40 手没有提子，双方和棋。"
            elif reason == "fewer_than_three":
                text += "一方在盘与待放的棋子合计不足三枚，胜负已分。"
            elif reason == "no_moves":
                text += "一方在行棋阶段无子可动，胜负已分。"
            if pvp:
                if status == "user_won":
                    text += f"{names[0]}（青方）赢下这局！"
                elif status == "bot_won":
                    text += f"{names[1]}（朱方）赢下这局！"
            elif status == "user_won":
                text += "你赢下这局！"
            elif status == "bot_won":
                text += "我赢下这局。"
            return text + "点“再来一局”可以重新开始。"
        if data.get("must_remove"):
            side = QING if data.get("next") == "human" else ZHU
            opp_color = "朱子" if side == QING else "青子"
            return text + f"成三！{actor(side)}请提走对手的一枚{opp_color}。"
        if pvp:
            nxt = names[0] if data.get("next") == "human" else names[1]
            return text + f"轮到{nxt}落子。"
        return text + ("轮到你了。" if data.get("next") == "human" else "轮到伙伴了。")


# Module-level convenience alias: the rule helper is defined as a staticmethod
# on the game class, and both the tests and lead-side probes import it directly.
parse_action = NineMorrisGame.parse_action
