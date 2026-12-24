"""Ultimate Tic-Tac-Toe (终极井字棋): nine 3x3 local boards inside a 3x3 macro board.

Rules implemented here
----------------------
* Nine local 3x3 boards sit in a 3x3 macro grid.  ``boards[b][c]`` is board
  ``b`` (0..8, row-major) and cell ``c`` (0..8, row-major); ``0`` empty,
  ``1`` = X, ``2`` = O.  X always moves first.
* ``active == -1`` means the mover may pick any open local board (the opening
  move, and after a local board closes).  ``active == b`` forces the mover to
  play inside local board ``b``.
* A move is ``{"action":"move","board":b,"cell":c}``.  The local board where
  the stone landed decides the opponent's next board: if that board is still
  open after the move, the opponent must play in local board ``c`` (the number
  of the cell just played).  If the played-in board just closed (three in a
  row or a full draw) or the target board is already closed, the opponent gets
  a free choice (``active = -1``).
* A local board closes the moment one side makes a local three-in-a-row; it
  stays closed forever even if some cells are still empty.  A full local board
  without a line is a draw.  ``macro[b]``: 0 open, 1 X won, 2 O won, 3 draw.
* The macro game is won when a side owns three local boards in a macro line
  (only won boards count; drawn boards belong to nobody).  If all nine local
  boards close without a macro line the whole game is a draw.
* Outcomes use the repository convention: ``user_won`` = X / seat 0 wins,
  ``bot_won`` = O / seat 1 wins, ``draw``, ``stopped``.  In PvP the top-level
  outcome is always seat-0 (X) relative; the shared shell mirrors it for seat
  1.  ``next`` still uses ``"human"`` for X and ``"ai"`` for O; in PvP both are
  people and the shell maps ``next`` to the seat to move.
* ``concede`` is a counted resignation (solo/party: O wins; PvP: the side to
  move resigns).  ``abandon`` is the shell's "放弃本局"/expiry path: it ends the
  view as ``stopped`` / ``abandoned`` without a winner and without counting a
  result.  Neither overwrites an already finished game.
* ``hint`` is read-only and simply reuses the AI heuristic for the side to
  move.  ``public`` is an explicit allowlist of client-safe values; this game
  has no hidden information, so the AI reads exactly the same public board.

AI: an iterative-deepening alpha-beta search over the public position (boards,
macro, active, side to move) with a node/time budget, tactical move ordering
(immediate macro wins, local wins/blocks, centre/corner preference, avoiding
handing the opponent a winning board or a free choice) and a heuristic
evaluation of macro lines, local two-in-a-row threats and centre control.
Randomness is only used to break exact ties when an ``rng`` is supplied.
"""

import asyncio
import json
import random
import time

from .game_api import BOARD_GAMES, Game, Turn

ULTIMATE_TTT_KEYS = ("ultimate_ttt",)

BOARD_COUNT = 9
CELL_COUNT = 9
EMPTY = 0
X = 1
O = 2
DRAW = 3
HUMAN = X          # seat 0 / "human" / party team
AI = O             # seat 1 / "ai"
SIDES = ("human", "ai")
STATUSES = ("playing", "user_won", "bot_won", "draw", "stopped")
TERMINAL = frozenset(("user_won", "bot_won", "draw", "stopped"))
RESULT_STATUSES = frozenset(("user_won", "bot_won", "draw"))
END_REASONS = frozenset(("macro_line", "all_closed", "resigned", "abandoned"))
RECENT_LIMIT = 12

AI_DELAY = 0.46
AI_TIME_LIMIT = 0.42
AI_NODE_LIMIT = 24000
AI_MAX_DEPTH = 5
HINT_TIME_LIMIT = 0.24
HINT_NODE_LIMIT = 10000
HINT_MAX_DEPTH = 4

WIN_SCORE = 1_000_000
_INF = WIN_SCORE * 10

LINES = (
    (0, 1, 2), (3, 4, 5), (6, 7, 8),
    (0, 3, 6), (1, 4, 7), (2, 5, 8),
    (0, 4, 8), (2, 4, 6),
)
MACRO_LINES = LINES
MACRO_LINES_BY_BOARD = tuple(tuple(line for line in MACRO_LINES if b in line) for b in range(9))
LINES_BY_CELL = tuple(tuple(line for line in LINES if c in line) for c in range(9))

# Heuristic weights (tuned by self-play / hand positions; see REPORT.md).
BOARD_WEIGHT = (3, 2, 3, 2, 4, 2, 3, 2, 3)      # corner / edge / centre local boards
CELL_WEIGHT = (2, 1, 2, 1, 3, 1, 2, 1, 2)       # corner / edge / centre cells
MACRO_POTENTIAL = (0, 60, 450)                   # 1 or 2 owned boards in a live line
LOCAL_POTENTIAL = (0, 2, 12)                     # 1 or 2 stones in a live local line

_BROKEN_STATE_TEXT = (
    "这局棋的存档好像缺了一角，暂时没法接着走；可以点“再来一局”重新摆一盘。"
)
_COORDINATES = (
    "棋盘由 9 个 3×3 小棋盘排成 3×3 大局，宫位与格位都按行优先编号 0–8（左上为 0，右下为 8）："
    "第 b 宫位于大局第 b//3+1 行、第 b%3+1 列；宫内第 c 格位于宫内第 c//3+1 行、第 c%3+1 列。"
    "boards[b][c] 取值：0=空，1=X（先手 / 席 0 / 用户或好友队），2=O（后手 / 席 1 / 伙伴）。"
    "active=-1 表示可以自由选择任意未结束的小棋盘，active=0..8 表示这一手必须下在该宫。"
    "macro 每项：0=开放，1=X 赢下该宫，2=O 赢下该宫，3=平局封盘；local_winning_lines 给出各已赢小盘的三连线，"
    "macro_winning_line 给出大局三连的三个宫号。"
)
_RULES_BRIEF = (
    "9 个 3×3 小棋盘排成 3×3 大局，X 先手。每步落下的格子编号决定对手下一手必须去的宫："
    "落在第 c 格，对手就要下第 c 宫；若该宫已结束或刚落子的小盘刚刚封盘（三连或平局），对手可自由选盘。"
    "小盘内三连即赢下并永久关闭该宫（即使还有空格）；9 宫全部结束且无人大局三连则为和棋。"
    "先在大局（只计赢下的小盘）里三宫连成一线者获胜。"
)


# ---------------------------------------------------------------------------
# Small board / coordinate helpers
# ---------------------------------------------------------------------------
def _empty_boards():
    return [[EMPTY] * CELL_COUNT for _ in range(BOARD_COUNT)]


def _flatten(boards):
    """Flatten a 9x9 nested list to the 81-int representation used by search."""
    flat = []
    for line in boards:
        flat.extend(line)
    return flat


def _unflatten(flat):
    return [flat[i * CELL_COUNT:(i + 1) * CELL_COUNT] for i in range(BOARD_COUNT)]


def _board_ok(raw):
    """Strictly validate the nested 9x9 boards: 9 lists of 9 ints in 0..2."""
    if not isinstance(raw, list) or len(raw) != BOARD_COUNT:
        return False
    for line in raw:
        if not isinstance(line, list) or len(line) != CELL_COUNT:
            return False
        for value in line:
            if type(value) is not int or value not in (EMPTY, X, O):
                return False
    return True


def _safe_boards(raw):
    """Defensive 9x9 copy of an untrusted value; anything odd becomes empty."""
    out = _empty_boards()
    if not isinstance(raw, list):
        return out
    for b in range(min(BOARD_COUNT, len(raw))):
        line = raw[b]
        if not isinstance(line, (list, tuple)):
            continue
        for c in range(min(CELL_COUNT, len(line))):
            value = line[c]
            if type(value) is int and value in (X, O):
                out[b][c] = value
    return out


def _local_result_at(flat, b):
    """Return (winner 0/1/2/3, winning line or None) for local board *b*."""
    base = b * CELL_COUNT
    for piece in (X, O):
        for line in LINES:
            if (flat[base + line[0]] == piece and flat[base + line[1]] == piece
                    and flat[base + line[2]] == piece):
                return piece, line
    for i in range(base, base + CELL_COUNT):
        if flat[i] == EMPTY:
            return EMPTY, None
    return DRAW, None


def _derive_macro(flat):
    """Recompute macro results and local winning lines from the stones alone.

    This is the single source of truth for projections: even a hand-edited or
    corrupt ``macro`` list can never hide a line that is visible on the board.
    """
    macro = [EMPTY] * BOARD_COUNT
    local_lines = []
    for b in range(BOARD_COUNT):
        result, line = _local_result_at(flat, b)
        if result == EMPTY:
            continue
        macro[b] = result
        if line is not None:
            local_lines.append({"board": b, "piece": result, "line": list(line)})
    return macro, local_lines


def _macro_win(macro):
    """Return (winner 1/2 or 0, macro line list) for the first completed line."""
    for line in MACRO_LINES:
        value = macro[line[0]]
        if value in (X, O) and macro[line[1]] == value and macro[line[2]] == value:
            return value, list(line)
    return EMPTY, []


def _closed(macro):
    return all(value != EMPTY for value in macro)


def _active_valid(flat, macro, active):
    """True when ``active`` is a playable local board (open and not full)."""
    if type(active) is not int or not 0 <= active < BOARD_COUNT or macro[active] != EMPTY:
        return False
    base = active * CELL_COUNT
    for i in range(base, base + CELL_COUNT):
        if flat[i] == EMPTY:
            return True
    return False


def _normalize_active(flat, macro, active):
    """Closed / malformed / full forced board degrades to a free choice (-1)."""
    return active if _active_valid(flat, macro, active) else -1


def _legal_move_pairs(flat, macro, active):
    """All legal ``(board, cell)`` pairs for the side to move, sorted."""
    moves = []
    if _active_valid(flat, macro, active):
        boards = (active,)
    else:
        boards = tuple(b for b in range(BOARD_COUNT) if macro[b] == EMPTY and
                       any(flat[b * CELL_COUNT + c] == EMPTY for c in range(CELL_COUNT)))
    for b in boards:
        base = b * CELL_COUNT
        for c in range(CELL_COUNT):
            if flat[base + c] == EMPTY:
                moves.append((b, c))
    return moves


def _legal_boards(flat, macro, active):
    if _active_valid(flat, macro, active):
        return [active]
    return [b for b in range(BOARD_COUNT) if macro[b] == EMPTY and
            any(flat[b * CELL_COUNT + c] == EMPTY for c in range(CELL_COUNT))]


def _int_or(value, default=0):
    return value if type(value) is int and value >= 0 else default


def _clean_seat_names(value):
    names = []
    if isinstance(value, (list, tuple)):
        for item in list(value)[:2]:
            names.append(item.strip() if isinstance(item, str) and item.strip() else "")
    while len(names) < 2:
        names.append("")
    return names


def _clean_move(raw):
    """Return a fresh ``{board, cell, seat, piece}`` move record, or ``None``."""
    if not isinstance(raw, dict):
        return None
    board, cell = raw.get("board"), raw.get("cell")
    if type(board) is not int or type(cell) is not int:
        return None
    if not (0 <= board < BOARD_COUNT and 0 <= cell < CELL_COUNT):
        return None
    seat = raw.get("seat")
    piece = raw.get("piece")
    if type(seat) is not int or seat not in (0, 1):
        if type(piece) is int and piece in (X, O):
            seat = piece - 1
        else:
            return None
    if type(piece) is not int or piece not in (X, O):
        piece = seat + 1
    # Normalise to the seat convention: seat 0 is always X (1), seat 1 always O (2).
    piece = seat + 1
    return {"board": board, "cell": cell, "seat": seat, "piece": piece}


def _payload_index(value):
    """A 0..8 index, or a ``[row, col]`` pair of 0..2 ints, or ``None``."""
    if type(value) is int:
        return value if 0 <= value < 9 else None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        row, col = value
        if type(row) is int and type(col) is int and 0 <= row < 3 and 0 <= col < 3:
            return row * 3 + col
    return None


def _board_label(b):
    return f"第 {b + 1} 宫"


def _cell_label(c):
    return f"第 {c + 1} 格"


def _board_position(b):
    return f"第 {b // 3 + 1} 行第 {b % 3 + 1} 列"


def _cell_position(c):
    return f"第 {c // 3 + 1} 行第 {c % 3 + 1} 列"


def _move_text(b, c):
    return f"第 {b + 1} 宫第 {c + 1} 格"


def _seat_names(data):
    names = _clean_seat_names(data.get("seat_names") if isinstance(data, dict) else None)
    return [names[0] or "玩家 1", names[1] or "玩家 2"]


def _is_pvp(data):
    return isinstance(data, dict) and bool(data.get("pvp"))


# ---------------------------------------------------------------------------
# Rule engine on flat boards (shared by advance and the search)
# ---------------------------------------------------------------------------
def _make_move(flat, macro, b, c, side):
    """Apply a legal stone to copies of ``flat``/``macro``.

    Returns ``(new_flat, new_macro, next_active, outcome)`` where outcome is
    ``0`` while play continues, the winning side (1/2) on a macro line, or
    ``DRAW`` (3) when the last local board closes without a macro winner.
    ``next_active`` is the forced local board for the opponent, or -1.
    """
    new_flat = flat[:]
    new_macro = macro[:]
    base = b * CELL_COUNT
    new_flat[base + c] = side
    local = EMPTY
    for line in LINES:
        if (new_flat[base + line[0]] == side and new_flat[base + line[1]] == side
                and new_flat[base + line[2]] == side):
            local = side
            break
    if local == EMPTY:
        filled = True
        for i in range(base, base + CELL_COUNT):
            if new_flat[i] == EMPTY:
                filled = False
                break
        if filled:
            local = DRAW
    if local != EMPTY:
        new_macro[b] = local
    outcome = EMPTY
    if local == side:
        for line in MACRO_LINES_BY_BOARD[b]:
            if (new_macro[line[0]] == side and new_macro[line[1]] == side
                    and new_macro[line[2]] == side):
                outcome = side
                break
    if outcome == EMPTY and all(value != EMPTY for value in new_macro):
        outcome = DRAW
    if outcome != EMPTY:
        return new_flat, new_macro, -1, outcome
    # Forced-board rule: the cell number points at the opponent's next board.
    target = c
    if local == EMPTY and new_macro[target] == EMPTY:
        target_base = target * CELL_COUNT
        for i in range(target_base, target_base + CELL_COUNT):
            if new_flat[i] == EMPTY:
                return new_flat, new_macro, target, EMPTY
    return new_flat, new_macro, -1, EMPTY


# ---------------------------------------------------------------------------
# AI: iterative-deepening alpha-beta
# ---------------------------------------------------------------------------
class _SearchAbort(Exception):
    """Internal: the node or time budget for this move was exhausted."""


class _Searcher:
    __slots__ = ("deadline", "node_limit", "nodes")

    def __init__(self, deadline, node_limit):
        self.deadline = deadline
        self.node_limit = node_limit
        self.nodes = 0

    def tick(self):
        self.nodes += 1
        if self.nodes > self.node_limit:
            raise _SearchAbort()
        if (self.nodes & 15) == 0 and time.monotonic() > self.deadline:
            raise _SearchAbort()


def _local_win_at(flat, b, c, side):
    """Would *side* placing a stone at empty cell *c* of board *b* make a line?"""
    base = b * CELL_COUNT
    for line in LINES_BY_CELL[c]:
        ok = True
        for i in line:
            if i != c and flat[base + i] != side:
                ok = False
                break
        if ok:
            return True
    return False


def _has_local_win(flat, b, side):
    """Does *side* have a local winning move available in board *b*?"""
    base = b * CELL_COUNT
    for line in LINES:
        stones = 0
        empties = 0
        blocked = False
        for i in line:
            value = flat[base + i]
            if value == side:
                stones += 1
            elif value == EMPTY:
                empties += 1
            else:
                blocked = True
                break
        if not blocked and stones == 2 and empties == 1:
            return True
    return False


def _macro_completes(macro, b, side):
    """Would *side* owning local board *b* complete a macro three-in-a-row?"""
    for line in MACRO_LINES_BY_BOARD[b]:
        ok = True
        for i in line:
            if i != b and macro[i] != side:
                ok = False
                break
        if ok:
            return True
    return False


def _immediate_macro_win(flat, macro, active, side):
    """Can *side*, to move now, win the whole game in one move?"""
    if active >= 0:
        return (macro[active] == EMPTY and _macro_completes(macro, active, side)
                and _has_local_win(flat, active, side))
    for b in range(BOARD_COUNT):
        if macro[b] == EMPTY and _macro_completes(macro, b, side) and _has_local_win(flat, b, side):
            return True
    return False


def _evaluate(flat, macro, active, side):
    """Static score of a non-terminal position from the side-to-move's view."""
    if _immediate_macro_win(flat, macro, active, side):
        return WIN_SCORE // 2
    score_x = 0
    for line in MACRO_LINES:
        v0, v1, v2 = macro[line[0]], macro[line[1]], macro[line[2]]
        if v0 == DRAW or v1 == DRAW or v2 == DRAW:
            continue
        nx = (v0 == X) + (v1 == X) + (v2 == X)
        no = (v0 == O) + (v1 == O) + (v2 == O)
        if nx and no:
            continue
        if nx:
            score_x += MACRO_POTENTIAL[nx]
        elif no:
            score_x -= MACRO_POTENTIAL[no]
    for b in range(BOARD_COUNT):
        if macro[b] != EMPTY:
            continue
        base = b * CELL_COUNT
        weight = BOARD_WEIGHT[b]
        for line in LINES:
            a = flat[base + line[0]]
            b2 = flat[base + line[1]]
            c2 = flat[base + line[2]]
            nx = (a == X) + (b2 == X) + (c2 == X)
            no = (a == O) + (b2 == O) + (c2 == O)
            if nx and no:
                continue
            if nx:
                score_x += LOCAL_POTENTIAL[nx] * weight
            elif no:
                score_x -= LOCAL_POTENTIAL[no] * weight
        for cell in (0, 2, 4, 6, 8):
            value = flat[base + cell]
            if value == X:
                score_x += CELL_WEIGHT[cell] * 2
            elif value == O:
                score_x -= CELL_WEIGHT[cell] * 2
    return score_x if side == X else -score_x


def _move_order_score(flat, macro, b, c, side):
    """Tactical move-ordering score (higher searched first)."""
    opp = O if side == X else X
    base = b * CELL_COUNT
    score = 0
    wins_local = _local_win_at(flat, b, c, side)
    if wins_local:
        score += 6000
        if _macro_completes(macro, b, side):
            score += 100_000
    elif _local_win_at(flat, b, c, opp):
        score += 2500
    score += CELL_WEIGHT[c] * 4 + BOARD_WEIGHT[b] * 3
    # Do not hand the opponent a board where they can win a local line at once.
    if macro[c] == EMPTY and _has_local_win(flat, c, opp):
        score -= 900
    closes = wins_local
    if not closes:
        closes = True
        for i in range(base, base + CELL_COUNT):
            if i != base + c and flat[i] == EMPTY:
                closes = False
                break
    if closes:
        score -= 120
    elif macro[c] != EMPTY:
        score -= 60
    return score


def _ordered_moves(flat, macro, active, side, moves, rng=None):
    """Order legal moves: tactical wins/blocks first, then centre/corner."""
    if len(moves) <= 1:
        return list(moves)
    scored = []
    for index, (b, c) in enumerate(moves):
        score = _move_order_score(flat, macro, b, c, side)
        tie = rng.random() if rng is not None else -index * 1e-6
        scored.append((score, tie, (b, c)))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored]


def _negamax(searcher, flat, macro, active, side, depth, alpha, beta, ply):
    searcher.tick()
    if depth <= 0:
        return _evaluate(flat, macro, active, side)
    moves = _legal_move_pairs(flat, macro, active)
    if not moves:
        return 0
    ordered = _ordered_moves(flat, macro, active, side, moves)
    best = -_INF
    for b, c in ordered:
        new_flat, new_macro, new_active, outcome = _make_move(flat, macro, b, c, side)
        if outcome == side:
            score = WIN_SCORE - ply
        elif outcome == DRAW:
            score = 0
        else:
            score = -_negamax(searcher, new_flat, new_macro, new_active, O if side == X else X,
                              depth - 1, -beta, -alpha, ply + 1)
        if score > best:
            best = score
            if best > alpha:
                alpha = best
                if alpha >= beta:
                    break
    return best


def _search_root(searcher, flat, macro, active, side, depth, ordered, previous):
    seq = ordered
    if previous is not None and previous in ordered:
        seq = [previous] + [move for move in ordered if move != previous]
    alpha = -_INF
    best_score = -_INF
    best_move = seq[0]
    for b, c in seq:
        searcher.tick()
        new_flat, new_macro, new_active, outcome = _make_move(flat, macro, b, c, side)
        if outcome == side:
            score = WIN_SCORE - 1
        elif outcome == DRAW:
            score = 0
        else:
            score = -_negamax(searcher, new_flat, new_macro, new_active, O if side == X else X,
                              depth - 1, -_INF, -alpha, 1)
        if score > best_score:
            best_score = score
            best_move = (b, c)
            if score > alpha:
                alpha = score
        if best_score >= WIN_SCORE - 100:
            break
    return best_score, best_move


def choose_move(flat, macro, active, side, *, time_limit=AI_TIME_LIMIT,
                node_limit=AI_NODE_LIMIT, max_depth=AI_MAX_DEPTH, rng=None):
    """Pick a legal ``(board, cell)`` for *side* from public information only.

    ``flat`` is 81 ints, ``macro`` 9 ints, ``active`` -1..8 and ``side`` 1/2.
    The function is pure (it copies both lists), always returns a legal move or
    ``None`` when the position has no legal move, and never exceeds the node or
    time budget by more than one node / a few milliseconds of checking.
    """
    flat = list(flat)
    macro = list(macro)
    active = _normalize_active(flat, macro, active)
    moves = _legal_move_pairs(flat, macro, active)
    if not moves:
        return None
    ordered = _ordered_moves(flat, macro, active, side, moves, rng=rng)
    # A macro win in one is always taken at once (no search needed).
    for b, c in ordered:
        _, _, _, outcome = _make_move(flat, macro, b, c, side)
        if outcome == side:
            return (b, c)
    deadline = time.monotonic() + max(0.02, float(time_limit))
    searcher = _Searcher(deadline, max(1, int(node_limit)))
    best = ordered[0]
    for depth in range(1, max(1, int(max_depth)) + 1):
        try:
            score, move = _search_root(searcher, flat, macro, active, side, depth, ordered, best)
        except _SearchAbort:
            break
        if move is not None:
            best = move
        if score >= WIN_SCORE - 100:
            break
        if searcher.nodes >= searcher.node_limit or time.monotonic() > deadline:
            break
    return best


# ---------------------------------------------------------------------------
# The game
# ---------------------------------------------------------------------------
class UltimateTttGame(Game):
    companion_speech = False
    player_roles = {
        "human": "用户玩家执 X（先手，席 0）",
        "ai": "你，AI 伙伴执 O（后手，席 1）",
    }
    name = "终极井字棋"
    short_name = "终极井字"
    aliases = {
        "ultimate_ttt", "ultimate tic-tac-toe", "ultimate tic tac toe", "uttt",
        "ultimate", "终极井字棋", "终极井字", "九宫井字棋",
    }
    description = "九宫连九宫，送子定去向，三线小盘定大局。"
    icon = "九"
    category = BOARD_GAMES
    duration = "5–10 分钟"
    web_script = "games/ultimate-ttt.js"
    quick_messages = (
        ("这步怎么样？", "你觉得我刚才这一步怎么样？"),
        ("教我想想", "能教我怎么看眼前的终极井字棋局面吗？先聊思路，别替我落子。"),
        ("别放水哦", "认真一点，别故意让我，我想好好下一局。"),
        ("九宫小课堂", "用几句话讲讲终极井字棋的送子、封盘和自由选盘规则吧。"),
    )

    SEARCH_DEPTH = AI_MAX_DEPTH
    NODE_LIMIT = AI_NODE_LIMIT
    TIME_LIMIT = AI_TIME_LIMIT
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
            "boards": _empty_boards(),
            "macro": [EMPTY] * BOARD_COUNT,
            "active": -1,
            "next": "human",
            "status": "playing",
            "outcome": "",
            "finished": False,
            "end_reason": "",
            "move_count": 0,
            "last_move": None,
            "recent_moves": [],
            "macro_winning_line": [],
            "local_winning_lines": [],
        }
        if isinstance(config, dict) and config.get("pvp"):
            names = _clean_seat_names(config.get("seat_names"))
            data["pvp"] = True
            data["seat_names"] = [names[0] or "玩家 1", names[1] or "玩家 2"]
        return data

    def restart(self, config, rng, previous_view):
        """Fresh empty board; PvP marker and both names survive a rematch."""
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
        return "你" if side == X else "我"

    def opening(self, data):
        rules = (
            "9 个 3×3 小棋盘排成 3×3 大局。你执 X 先手，我执 O 后手；"
            "每一步落下的格子编号决定对手下一手必须去的宫，如果那个宫已经结束、或者你刚落子的小盘刚刚封盘，"
            "对手就可以自由选盘。小盘内先三连者赢下该宫并永久关闭它；"
            "先在大局里用赢下的小盘三宫连成一线的人获胜（平局的小盘不算任何一方），9 宫全部结束仍无人三连则和棋。"
            "第一步可以下在任意小盘的任意空格。"
        )
        if self._is_pvp(data):
            first, second = self._seat_names(data)
            return Turn(
                f"双人终极井字棋开始：{first} 执 X（先手、席 0），{second} 执 O（后手、席 1）。"
                "9 个 3×3 小棋盘排成 3×3 大局；每一步落下的格子编号决定对手下一手必须去的宫，"
                "若该宫已结束或刚落子的小盘刚刚封盘（三连或平局），对手可自由选盘。"
                "小盘内三连者赢下该宫并永久关闭；先在大局里三宫连成一线者获胜，9 宫全部结束仍无人三连则和棋。"
                f"第一步可下在任意未结束的小盘。{first}，请先走。",
                generated=True,
            )
        return Turn("来下终极井字棋吧！" + rules + "你先请。", generated=True)

    def instructions(self, data):
        rules = (
            "终极井字棋（Ultimate Tic-Tac-Toe）：9 个 3×3 小棋盘排成 3×3 大局，宫位与格位均按行优先编号 0–8"
            "（左上为 0，右下为 8；第 b 宫在大局第 b//3+1 行、第 b%3+1 列，宫内第 c 格在宫内第 c//3+1 行、第 c%3+1 列）。"
            "X 先手，双方轮流在空格落子：每一步必须下在规则指定的小盘里；若轮到你自由选盘，可以下在任意尚未结束的小盘。"
            "你落在小盘的第 c 格后，对手下一步就必须下第 c 宫；如果该宫已经结束，或者你刚落子的小盘因为三连或下满而刚刚封盘，"
            "对手下一步就自由选盘。小盘里横、竖、斜任意三连就赢下该宫，该宫从此永久关闭（即使还有空格也不能再落子）；"
            "小盘 9 格占满仍无人三连则平局封盘，平局的小盘不作为任何一方的大局连线。"
            "大局只计赢下的小盘：某方在 3×3 小盘结果中横、竖、斜三连就立即赢下整局；9 个小盘全部关闭且无人三连则大盘和棋。"
            "点任意发亮的空格即可落子；不能点已关闭的小盘、已占格或当前不该下的小盘。"
        )
        if self._is_pvp(data):
            first, second = self._seat_names(data)
            head = f"双人对战：{first} 执 X（先手、席 0），{second} 执 O（后手、席 1）。"
        else:
            head = "你执 X（先手），伙伴执 O（后手）。"
        return head + rules + self._situation_sentence(data)

    def _situation_sentence(self, data):
        """One readable line describing the current legal boards (for text UIs)."""
        if not isinstance(data, dict) or not _board_ok(data.get("boards")):
            return ""
        flat = _flatten(data["boards"])
        macro, _ = _derive_macro(flat)
        status = data.get("status", "playing")
        if status != "playing":
            return "当前这局已经结束。"
        active = _normalize_active(flat, macro, data.get("active"))
        next_name = data.get("next") if data.get("next") in SIDES else "human"
        side = X if next_name == "human" else O
        if self._is_pvp(data):
            actor = self._seat_names(data)[side - 1]
        else:
            actor = "你" if side == X else "伙伴"
        if active >= 0:
            where = f"必须下第 {active + 1} 宫（{_board_position(active)}）"
        else:
            boards = _legal_boards(flat, macro, active)
            where = "可自由选择：" + ("、".join(f"第 {b + 1} 宫" for b in boards) if boards else "无")
        return f"当前共走了 {_int_or(data.get('move_count'), 0)} 手，轮到{actor}；{where}。"

    # ---------------------------------------------------------------- parsing
    @staticmethod
    def parse_action(text):
        """Return ``(board, cell)`` or ``None``.

        Primary payload: ``{"action":"move","board":b,"cell":c}`` with integer
        indices 0..8.  The action key may be omitted, and is also allowed to be
        "place"/"play".  As a convenience ``board``/``cell`` may be given as
        ``[row, col]`` pairs of 0..2 ints, or the whole target as ``at: [b, c]``
        / ``move: [b, c]``.  Booleans, floats, strings and out-of-range values
        are refused.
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
        if action is not None:
            if not isinstance(action, str) or action.strip().lower() not in ("move", "place", "play"):
                return None
        board = cell = None
        if "board" in raw or "cell" in raw:
            board = _payload_index(raw.get("board"))
            cell = _payload_index(raw.get("cell"))
        else:
            pair = raw.get("at", raw.get("move"))
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                board = _payload_index(pair[0])
                cell = _payload_index(pair[1])
        if board is None or cell is None:
            return None
        return board, cell

    # ------------------------------------------------------------- lifecycle ops
    @staticmethod
    def _set_terminal(data, outcome, reason):
        data["status"] = outcome
        data["outcome"] = outcome
        data["finished"] = True
        data["next"] = "finished"
        data["end_reason"] = reason
        data["active"] = -1

    def _commit_move(self, data, flat, macro, b, c, side):
        """Apply a validated move to ``data`` in place and return the record."""
        new_flat, new_macro, new_active, outcome = _make_move(flat, macro, b, c, side)
        data["boards"] = _unflatten(new_flat)
        data["macro"] = new_macro
        move = {"board": b, "cell": c, "seat": side - 1, "piece": side}
        data["move_count"] = _int_or(data.get("move_count"), 0) + 1
        data["last_move"] = dict(move)
        recent = data.get("recent_moves")
        cleaned = []
        if isinstance(recent, list):
            for item in recent[-(RECENT_LIMIT - 1):]:
                safe = _clean_move(item)
                if safe is not None:
                    cleaned.append(safe)
        cleaned.append(dict(move))
        data["recent_moves"] = cleaned[-RECENT_LIMIT:]
        local_lines = []
        for board in range(BOARD_COUNT):
            if new_macro[board] in (X, O):
                base = board * CELL_COUNT
                for line in LINES:
                    if (new_flat[base + line[0]] == new_macro[board]
                            and new_flat[base + line[1]] == new_macro[board]
                            and new_flat[base + line[2]] == new_macro[board]):
                        local_lines.append({"board": board, "piece": new_macro[board], "line": list(line)})
                        break
        data["local_winning_lines"] = local_lines
        winner, macro_line = _macro_win(new_macro)
        data["macro_winning_line"] = list(macro_line)
        if outcome != EMPTY:
            if outcome == DRAW:
                self._set_terminal(data, "draw", "all_closed")
            elif outcome == X:
                self._set_terminal(data, "user_won", "macro_line")
            else:
                self._set_terminal(data, "bot_won", "macro_line")
        else:
            other = O if side == X else X
            data["next"] = "ai" if other == O else "human"
            data["active"] = new_active
            data["status"] = "playing"
            data["outcome"] = ""
            data["finished"] = False
            data["end_reason"] = ""
        return move

    def _compose_turn_text(self, data, side, b, c):
        actor = self._actor_word(data, side)
        piece = "X" if side == X else "O"
        text = f"{actor}在{_move_text(b, c)}落下 {piece}。"
        local = data["macro"][b]
        if local == side:
            text += f"小盘三连！{_board_label(b)}归{'X' if side == X else 'O'}方所有，从此封盘。"
        elif local == DRAW:
            text += f"{_board_label(b)}九格下满，平局封盘。"
        if data.get("finished"):
            if data["status"] == "draw":
                text += "九个宫全部结束，无人连成大局三线，大盘和棋。"
            else:
                line = data.get("macro_winning_line") or []
                if len(line) == 3:
                    text += f"第 {'、'.join(str(i + 1) for i in line)} 宫连成一线，大局三连！"
                if self._is_pvp(data):
                    names = self._seat_names(data)
                    if data["status"] == "user_won":
                        text += f"{names[0]}（X 方）赢下这局！"
                    else:
                        text += f"{names[1]}（O 方）赢下这局！"
                elif data["status"] == "user_won":
                    text += "你赢下这局！"
                else:
                    text += "我赢下这局。"
            return text + "点“再来一局”可以重新开始。"
        other = O if side == X else X
        other_name = self._actor_word(data, other)
        active = data.get("active", -1)
        if active >= 0:
            text += (f"接下来必须下{_board_label(active)}（{_board_position(active)}），"
                     f"轮到{other_name}。")
        else:
            text += f"接下来可以自由选择任意未结束的小棋盘，轮到{other_name}。"
        return text

    # ------------------------------------------------------------------ advance
    def advance(self, data, text, rng):
        """Apply one legal submitted move.  Illegal payloads never mutate state."""
        if not isinstance(data, dict) or not _board_ok(data.get("boards")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", generated=True)
        status = data.get("status", "playing")
        if status != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        flat = _flatten(data["boards"])
        macro, _ = _derive_macro(flat)
        winner, _ = _macro_win(macro)
        if winner or _closed(macro):
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        pvp = self._is_pvp(data)
        side_name = data.get("next")
        if side_name not in SIDES:
            return Turn("当前轮到哪一方还不明确，请刷新后再试。", generated=True)
        if not pvp and side_name != "human":
            return Turn("等我走完这一手，就轮到你了。", generated=True)
        side = X if side_name == "human" else O
        active = _normalize_active(flat, macro, data.get("active"))
        parsed = self.parse_action(text)
        if parsed is None:
            return Turn(
                '这一步没看懂。点发亮的空格落子；也支持 {"action":"move","board":0,"cell":4}'
                "（board/cell 为 0–8 的整数）。",
                generated=True,
            )
        b, c = parsed
        if macro[b] != EMPTY:
            reason = "平局封盘" if macro[b] == DRAW else "已经分出胜负"
            return Turn(f"{_board_label(b)}已经结束（{reason}），不能再落子了。", generated=True)
        if flat[b * CELL_COUNT + c] != EMPTY:
            return Turn(f"{_move_text(b, c)}已经有棋子了，换一个空格吧。", generated=True)
        if active >= 0 and b != active:
            return Turn(
                f"这一手必须下{_board_label(active)}（{_board_position(active)}），不能下{_board_label(b)}。",
                generated=True,
            )
        if not any(flat[b * CELL_COUNT + i] == EMPTY for i in range(CELL_COUNT)):
            return Turn(f"{_board_label(b)}已经没有空位了，换一个未结束的小盘吧。", generated=True)
        self._commit_move(data, flat, macro, b, c, side)
        finished = bool(data.get("finished"))
        outcome = data.get("outcome", "") if finished else ""
        return Turn(self._compose_turn_text(data, side, b, c), "playful", finished, outcome, generated=True)

    # ---------------------------------------------------------------------- AI
    def ai_delay(self, data):
        if not isinstance(data, dict) or self._is_pvp(data):
            return None
        if not _board_ok(data.get("boards")) or data.get("finished"):
            return None
        if data.get("status", "playing") != "playing" or data.get("next") != "ai":
            return None
        return self.AI_DELAY

    def _seed_from_rng(self, rng):
        if rng is not None and hasattr(rng, "randrange"):
            try:
                return rng.randrange(1 << 30)
            except Exception:  # pragma: no cover - exotic rng stand-ins
                return None
        return None

    async def ai_turn(self, data, rng, speak):
        """Play one O move for the companion (never in PvP)."""
        if not isinstance(data, dict) or self._is_pvp(data):
            return Turn("双人对战由两位玩家轮流落子，不需要自动代走。", generated=True)
        if not _board_ok(data.get("boards")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", generated=True)
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        if data.get("next") != "ai":
            return Turn("轮到你了：点任意发亮的空格落子。", generated=True)
        flat = _flatten(data["boards"])
        macro, _ = _derive_macro(flat)
        winner, _ = _macro_win(macro)
        if winner or _closed(macro):
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        active = _normalize_active(flat, macro, data.get("active"))
        legal = _legal_move_pairs(flat, macro, active)
        if not legal:
            return Turn("现在没有可以落子的地方了……", generated=True)
        seed = self._seed_from_rng(rng)
        try:
            picked = await asyncio.to_thread(
                choose_move, flat, macro, active, O,
                time_limit=self.TIME_LIMIT, node_limit=self.NODE_LIMIT,
                max_depth=self.SEARCH_DEPTH, rng=None if seed is None else random.Random(seed))
        except Exception:  # pragma: no cover - a search bug must never trap the room
            picked = None
        if picked is None or picked not in legal:
            # Local fallback: always a legal, centre-first move.
            picked = min(legal, key=lambda item: (CELL_WEIGHT[item[1]] + BOARD_WEIGHT[item[0]]), reverse=True)
        b, c = picked
        self._commit_move(data, flat, macro, b, c, O)
        finished = bool(data.get("finished"))
        outcome = data.get("outcome", "") if finished else ""
        return Turn(self._compose_turn_text(data, O, b, c), "playful", finished, outcome, generated=True)

    # -------------------------------------------------------------------- hint
    def _hint_reason(self, flat, macro, active, b, c, side):
        new_flat, new_macro, _, outcome = _make_move(flat, macro, b, c, side)
        if outcome == side:
            return "这一手落下就能在九宫里连成大局三线，直接赢下整局！"
        if outcome == DRAW:
            return "这一手会结束最后一个宫，大盘和棋。"
        bits = []
        if new_macro[b] == side:
            if _macro_completes(macro, b, side):
                bits.append(f"拿下{_board_label(b)}就能完成大局三线")
            else:
                bits.append(f"能拿下{_board_label(b)}")
        elif _macro_completes(macro, b, side) and _has_local_win(flat, b, O):
            bits.append(f"能挡住对手在{_board_label(b)}完成大局三线")
        # Did the move leave the opponent a forced board where they can win a local line?
        if new_macro[b] == side or (new_macro[b] == DRAW):
            bits.append("落子后小盘封盘，对手会获得自由选盘")
        elif new_macro[c] == EMPTY and _has_local_win(new_flat, c, O):
            bits.append("注意下一手对手在目标宫还有小盘三连的机会")
        if not bits:
            bits.append("兼顾了当前小盘的先手和中心控制")
        return "，".join(bits) + "。"

    def hint(self, data):
        """Read-only suggestion for the side to move (never mutates ``data``)."""
        if not isinstance(data, dict) or not _board_ok(data.get("boards")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", generated=True)
        status = data.get("status", "playing")
        if status != "playing":
            return Turn("这一局已经结束了，想继续可以点“再来一局”。", "relaxed", generated=True)
        flat = _flatten(data["boards"])
        macro, _ = _derive_macro(flat)
        winner, _ = _macro_win(macro)
        if winner or _closed(macro):
            return Turn("这一局已经结束了，想继续可以点“再来一局”。", "relaxed", generated=True)
        pvp = self._is_pvp(data)
        side_name = data.get("next")
        if side_name not in SIDES:
            return Turn("当前轮到哪一方还不明确，稍后再试。", generated=True)
        side = X if side_name == "human" else O
        if not pvp and side_name != "human":
            return Turn("等我把这一手走好，再给你提示。", generated=True)
        active = _normalize_active(flat, macro, data.get("active"))
        legal = _legal_move_pairs(flat, macro, active)
        if not legal:
            return Turn("现在没有可以落子的地方了。", "relaxed", generated=True)
        picked = choose_move(
            flat, macro, active, side,
            time_limit=min(HINT_TIME_LIMIT, self.TIME_LIMIT),
            node_limit=min(HINT_NODE_LIMIT, self.NODE_LIMIT),
            max_depth=min(HINT_MAX_DEPTH, self.SEARCH_DEPTH))
        if picked is None or picked not in legal:
            picked = min(legal, key=lambda item: (CELL_WEIGHT[item[1]] + BOARD_WEIGHT[item[0]]), reverse=True)
        b, c = picked
        prefix = f"提示：{self._seat_names(data)[side - 1]}，" if pvp else "提示："
        piece = "X" if side == X else "O"
        sentence = (f"{prefix}建议在{_move_text(b, c)}（{_board_label(b)}{_board_position(b)}·"
                    f"{_cell_position(c)}）落下 {piece}。")
        return Turn(sentence + self._hint_reason(flat, macro, active, b, c, side), generated=True)

    # ------------------------------------------------------------------ concede
    def concede(self, data):
        """Solo/party: the user resigns (loss).  PvP: the side to move resigns."""
        if not isinstance(data, dict) or not _board_ok(data.get("boards")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", generated=True)
        pvp = self._is_pvp(data)
        status = data.get("status", "playing")
        if status != "playing":
            existing = data.get("outcome") if data.get("outcome") in TERMINAL else status
            if pvp:
                return Turn("这一局已经结束了，结果不再更改；想再战可以点“再来一局”。",
                            "relaxed", True, existing, generated=True)
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。",
                        "relaxed", True, existing, generated=True)
        moves = _int_or(data.get("move_count"), 0)
        if pvp:
            names = self._seat_names(data)
            side_name = data.get("next") if data.get("next") in SIDES else "human"
            loser_side = X if side_name == "human" else O
            outcome = "bot_won" if loser_side == X else "user_won"
            self._set_terminal(data, outcome, "resigned")
            winner_side = O if loser_side == X else X
            loser = names[loser_side - 1]
            winner = names[winner_side - 1]
            tail = f"已经走了 {moves} 手。" if moves else "棋盘才刚摆好，还没落子呢。"
            return Turn(
                f"{loser}认输了，这局由{winner}（{'X' if winner_side == X else 'O'} 方）拿下。"
                + tail + "点“再来一局”可以重新开始。",
                "relaxed", True, outcome, generated=True,
            )
        self._set_terminal(data, "bot_won", "resigned")
        tail = f"已经走了 {moves} 手。" if moves else "棋盘才刚摆好，还没落子呢。"
        return Turn(
            "好，这一局算你认输，我收下这一胜。" + tail + "想再玩时点“再来一局”，我们重新摆一盘。",
            "relaxed", True, "bot_won", generated=True,
        )

    def abandon(self, data):
        """Shell 放弃本局 / idle expiry: stop the view without a win or loss."""
        if not isinstance(data, dict) or not _board_ok(data.get("boards")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", True, "stopped", generated=True)
        status = data.get("status", "playing")
        if status in TERMINAL:
            existing = data.get("outcome") if data.get("outcome") in TERMINAL else status
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。",
                        "relaxed", True, existing, generated=True)
        self._set_terminal(data, "stopped", "abandoned")
        return Turn("这局已放弃，未计入胜负。想再玩时点“再来一局”。",
                    "relaxed", True, "stopped", generated=True)

    # -------------------------------------------------------------- projection
    def describe_action(self, data, text):
        """Human-readable activity line for the shared conversation transcript."""
        source = data if isinstance(data, dict) else {}
        pvp = bool(source.get("pvp"))
        side_name = source.get("next") if source.get("next") in SIDES else "human"
        side = X if side_name == "human" else O
        actor = self._seat_names(source)[side - 1] if pvp else ("你" if side == X else "我")
        parsed = self.parse_action(text)
        if parsed is None:
            return f"{actor}想落一子（这一步的输入没能看懂）"
        b, c = parsed
        boards = source.get("boards")
        if not _board_ok(boards):
            return f"{actor}想把棋子落在{_move_text(b, c)}"
        flat = _flatten(boards)
        macro, _ = _derive_macro(flat)
        base = f"{actor}想把棋子落在{_move_text(b, c)}"
        if macro[b] != EMPTY:
            return base + f"（{_board_label(b)}已经结束）"
        if flat[b * CELL_COUNT + c] != EMPTY:
            return base + "（那一格已经有棋子了）"
        return base

    def _last_event(self, source, status, end_reason, last, macro, local_lines, finished):
        if status == "stopped" or end_reason == "abandoned":
            return "这局已放弃，未计入胜负。"
        if end_reason == "resigned":
            if self._is_pvp(source):
                names = self._seat_names(source)
                if status == "user_won":
                    return f"{names[1]}（O 方）认输，{names[0]}（X 方）收下这局。"
                if status == "bot_won":
                    return f"{names[0]}（X 方）认输，{names[1]}（O 方）收下这局。"
            return "你认输了，这一局由伙伴收下。"
        if status == "draw":
            return "九宫全部结束，无人连成大局三线，大盘和棋。"
        if status in ("user_won", "bot_won"):
            line = source.get("macro_winning_line")
            if isinstance(line, list) and len(line) == 3 and all(type(i) is int and 0 <= i < 9 for i in line):
                return f"第 {'、'.join(str(i + 1) for i in line)} 宫连成一线，大局三连，胜负已分。"
            return "大局三连，胜负已分。"
        if last is None:
            return "新局开始，X 先手；第一步可自由选择任意未结束的小宫。"
        b, c = last["board"], last["cell"]
        piece = "X" if last["piece"] == X else "O"
        text = f"第 {b + 1} 宫第 {c + 1} 格落下 {piece}"
        if macro[b] in (X, O) and any(item.get("board") == b for item in local_lines):
            text += f"，拿下第 {b + 1} 宫"
        elif macro[b] == DRAW:
            text += f"，第 {b + 1} 宫平局封盘"
        return text + "。"

    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe fields; every value is a fresh copy."""
        source = data if isinstance(data, dict) else {}
        boards = _safe_boards(source.get("boards"))
        flat = _flatten(boards)
        macro, local_lines = _derive_macro(flat)
        raw_status = source.get("status")
        status = raw_status if raw_status in STATUSES else "playing"
        finished = status in TERMINAL
        outcome = status if finished else ""
        end_reason = ""
        if finished:
            raw_reason = source.get("end_reason")
            end_reason = raw_reason if isinstance(raw_reason, str) and raw_reason in END_REASONS else ""
        winner, macro_line = _macro_win(macro)
        if not finished and (winner or _closed(macro)):
            # A hand-built / corrupt save that says "playing" but shows a won or
            # fully closed macro board is projected as its true terminal state.
            if winner == X:
                status = outcome = "user_won"
                end_reason = "macro_line"
            elif winner == O:
                status = outcome = "bot_won"
                end_reason = "macro_line"
            else:
                status = outcome = "draw"
                end_reason = "all_closed"
            finished = True
        if finished:
            next_turn = "finished"
            active = -1
            legal_pairs = []
            if end_reason == "" and status in RESULT_STATUSES:
                if winner:
                    end_reason = "macro_line"
                elif _closed(macro):
                    end_reason = "all_closed"
            if end_reason not in END_REASONS:
                end_reason = ""
        else:
            next_turn = source.get("next") if source.get("next") in SIDES else "human"
            active = _normalize_active(flat, macro, source.get("active"))
            legal_pairs = _legal_move_pairs(flat, macro, active)
        side = X if next_turn == "human" else O
        seat = side - 1 if not finished else 0

        legal = [{"board": b, "cell": c, "seat": seat} for b, c in legal_pairs]
        legal_boards = _legal_boards(flat, macro, active) if not finished else []

        recent = []
        raw_recent = source.get("recent_moves")
        if isinstance(raw_recent, list):
            for item in raw_recent[-RECENT_LIMIT:]:
                move = _clean_move(item)
                if move is not None:
                    recent.append(move)
        last_move = _clean_move(source.get("last_move"))
        if last_move is None and recent:
            last_move = dict(recent[-1])

        # macro_winning_line: only meaningful for a decided macro game (derived).
        macro_winning_line = list(macro_line) if winner else []
        local_winning_lines = [dict(item, line=list(item["line"])) for item in local_lines]
        if not finished:
            macro_winning_line = []

        pvp = bool(source.get("pvp"))
        view = {
            "game_name": self.name,
            "boards": boards,
            "macro": macro,
            "active": active,
            "next": next_turn,
            "status": status,
            "outcome": outcome,
            "finished": finished,
            "end_reason": end_reason,
            "move_count": _int_or(source.get("move_count"), 0),
            "last_move": last_move,
            "recent_moves": recent,
            "macro_winning_line": macro_winning_line,
            "local_winning_lines": local_winning_lines,
            "legal_boards": legal_boards,
            "legal": legal,
            "legal_moves": [dict(item) for item in legal],
            "rules": _RULES_BRIEF,
            "coordinates": _COORDINATES,
            "last_event": self._last_event(source, status, end_reason, last_move, macro,
                                           local_winning_lines, finished),
        }
        if pvp:
            view["pvp"] = True
            view["seat_names"] = self._seat_names(source)
        return view

    def scene_details(self, view):
        """Committed facts about the position, last moves and result for chat."""
        if not isinstance(view, dict) or not view:
            return None
        status = view.get("status") if view.get("status") in STATUSES else "playing"
        pvp = bool(view.get("pvp"))
        names = self._seat_names(view) if pvp else ["用户", "AI伙伴"]
        next_turn = view.get("next") if view.get("next") in SIDES and status == "playing" else "finished"
        move_count = _int_or(view.get("move_count"), 0)

        boards = _safe_boards(view.get("boards"))
        flat = _flatten(boards)
        macro, _ = _derive_macro(flat)
        legal_pairs = _legal_move_pairs(flat, macro, _normalize_active(flat, macro, view.get("active"))) \
            if status == "playing" else []
        active = _normalize_active(flat, macro, view.get("active")) if status == "playing" else -1
        side = X if next_turn == "human" else O

        recent = []
        raw_recent = view.get("recent_moves")
        if isinstance(raw_recent, list):
            for item in raw_recent[-6:]:
                move = _clean_move(item)
                if move is None:
                    continue
                seat_label = "X 方" if move["seat"] == 0 else "O 方"
                recent.append({
                    "seat": move["seat"],
                    "side": seat_label,
                    "board": move["board"],
                    "cell": move["cell"],
                    "label": f"{seat_label} {_move_text(move['board'], move['cell'])}",
                })
        last = None
        raw_last = view.get("last_move")
        if isinstance(raw_last, dict):
            move = _clean_move(raw_last)
            if move is not None:
                seat_label = "X 方" if move["seat"] == 0 else "O 方"
                last = {"seat": move["seat"], "side": seat_label,
                        "board": move["board"], "cell": move["cell"],
                        "label": f"{seat_label} {_move_text(move['board'], move['cell'])}"}
        if last is None and recent:
            last = dict(recent[-1])

        x_boards = [b for b in range(9) if macro[b] == X]
        o_boards = [b for b in range(9) if macro[b] == O]
        drawn = [b for b in range(9) if macro[b] == DRAW]
        tally = (f"X 已拿下 {len(x_boards)} 宫、O 已拿下 {len(o_boards)} 宫、平局 {len(drawn)} 宫，"
                 f"共走了 {move_count} 手")
        if pvp:
            x_name, o_name = names
            if status == "user_won":
                summary = f"终极井字棋：{tally}，{x_name}（X 方）赢下这局。"
            elif status == "bot_won":
                summary = f"终极井字棋：{tally}，{o_name}（O 方）赢下这局。"
            elif status == "draw":
                summary = f"终极井字棋：{tally}，双方和棋。"
            elif status == "stopped":
                summary = f"终极井字棋：{tally}，这局已收起，未分胜负。"
            else:
                turn_name = x_name if next_turn == "human" else o_name
                summary = f"终极井字棋：{tally}，轮到{turn_name}落子。"
        else:
            if status == "user_won":
                summary = f"终极井字棋：{tally}，用户（X 方）赢下这局。"
            elif status == "bot_won":
                summary = f"终极井字棋：{tally}，AI 伙伴（O 方）赢下这局。"
            elif status == "draw":
                summary = f"终极井字棋：{tally}，双方和棋。"
            elif status == "stopped":
                summary = f"终极井字棋：{tally}，这局已收起，未分胜负。"
            else:
                turn_name = "用户" if next_turn == "human" else "AI 伙伴"
                summary = f"终极井字棋：{tally}，轮到{turn_name}落子。"
        if status == "playing":
            if active >= 0:
                summary += f"当前必须下第 {active + 1} 宫。"
            elif legal_pairs:
                boards_open = sorted({b for b, _ in legal_pairs})
                summary += "当前可自由选盘：" + "、".join(f"第 {b + 1} 宫" for b in boards_open) + "。"
        reason_text = {
            "macro_line": "大局三线达成。",
            "all_closed": "九宫全部结束，无人连成大局三线。",
            "resigned": "一方认输。",
            "abandoned": "这局已放弃，未计入胜负。",
        }.get(view.get("end_reason") if isinstance(view.get("end_reason"), str) else "", "")
        if reason_text and status in TERMINAL:
            summary += reason_text

        details = {
            "summary": summary,
            "move_count": move_count,
            "next": next_turn,
            "status": status,
            "outcome": status if status in TERMINAL else "",
            "macro": macro,
            "x_boards": x_boards,
            "o_boards": o_boards,
            "drawn_boards": drawn,
            "active": active,
            "recent_moves": recent,
        }
        if last is not None:
            details["last_move"] = last
            details["summary"] += f"最近一手：{last['label']}。"
        if pvp:
            details["pvp"] = True
            details["seat_names"] = list(names)
        return details


# Module-level convenience alias: the rule helper is defined as a staticmethod
# on the game class, and both the tests and lead-side probes import it directly.
parse_action = UltimateTttGame.parse_action
