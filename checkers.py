"""English draughts (American checkers) on an 8x8 board, with a local AI.

Rules implemented here (short kings, no flying kings):

* Only the dark squares ``(row + col) % 2 == 1`` are playable; ``row 0`` is
  the top row.  Red (seat 0, the user / party team) starts on rows 5-7 and
  moves *up*; black (seat 1, the companion AI) starts on rows 0-2 and moves
  *down*.  Red moves first.
* A man steps diagonally forward one square.  Captures jump over an adjacent
  opponent piece onto the empty square right behind it, forwards or backwards.
* Capturing is mandatory.  A multiple jump must be continued with the same
  piece until no more jumps exist, or until the man is crowned.
* A man that reaches the far row is promoted at once and the move ends there
  (even if the new king could keep jumping).  Kings walk and jump one diagonal
  step in any direction - short kings only.
* A side with no legal move loses; capturing every enemy piece also wins.
  Forty consecutive half-moves without a capture or a promotion is a draw.

The browser submits only ``{"action":"move","from":[r,c],"to":[r,c]}`` (one
hop at a time).  Legality, forced captures, chains, promotion, draw counting
and the AI all live in this module.  ``public`` is an explicit allowlist and
never hands out private search state.

PvP uses the repository-wide convention: ``next == "human"`` is seat 0 (red,
first) and ``next == "ai"`` is seat 1 (black, second); in PvP both seats are
human players.  During a multiple jump ``next`` stays on the moving seat and
``chain`` names the piece that must keep jumping, so the shared room shell
keeps handing the turn to the same seat (and schedules the AI again in solo).
"""

import asyncio
import json
import random
import time

from .game_api import BOARD_GAMES, Game, Turn

CHECKERS_KEYS = ("checkers",)

SIZE = 8
EMPTY = 0
RED_MAN = 1
RED_KING = 2
BLACK_MAN = 3
BLACK_KING = 4
RED = 1          # seat 0 / "human" / party team
BLACK = 2        # seat 1 / "ai"
HUMAN = RED
AI = BLACK

SIDES = ("human", "ai")
STATUSES = ("playing", "user_won", "bot_won", "draw", "stopped")
TERMINAL = frozenset(("user_won", "bot_won", "draw", "stopped"))
RESULT_STATUSES = frozenset(("user_won", "bot_won", "draw"))
DRAW_HALF_MOVES = 40
RECENT_LIMIT = 12
END_REASONS = frozenset(("captured_all", "no_moves", "forty_moves", "resigned"))

AI_DELAY = 0.42
CHAIN_AI_DELAY = 0.2
AI_SEARCH_DEPTH = 11
AI_NODE_LIMIT = 48000
AI_TIME_LIMIT = 0.62
AI_QUIESCENCE = 6
HINT_DEPTH = 7
HINT_NODE_LIMIT = 10000
HINT_TIME_LIMIT = 0.32

# Search constants (bitboards below).
MAN_VALUE = 100
KING_VALUE = 170
WIN_SCORE = 1_000_000
_INF = WIN_SCORE + 10_000

_BROKEN_STATE_TEXT = (
    "这局棋的存档好像缺了一角，暂时没法接着走；可以点“再来一局”重新摆一盘。"
)
_BROKEN_VIEW_RULES = (
    "8×8 西洋跳棋（English draughts / 美式跳棋，短王）：红方在下先手，黑方在上后手；"
    "深色格可走，兵斜向前一步，吃子可向前或向后跳，有吃必吃，连跳要走完；"
    "兵到最底线立即升王且这一手结束；王只能四斜向走一格；无合法着法判负，"
    "连续 40 个半回合无吃子无升王判和。"
)
_COORDINATES = (
    "棋盘 8×8：[行,列] 从 0 开始，左上角为 [0,0]，行号自上而下、列号自左而右；"
    "只有 (行+列) 为奇数的深色格可走。board 取值：0=空，1=红兵，2=红王，3=黑兵，4=黑王。"
    "红方（席 0 / human）在下、向上走；黑方（席 1 / ai）在上、向下走；红方先手。"
)

_RC_DIRS = ((-1, -1), (-1, 1), (1, -1), (1, 1))  # up-left, up-right, down-left, down-right


# ---------------------------------------------------------------------------
# Small board helpers (list-of-lists representation used for rule bookkeeping)
# ---------------------------------------------------------------------------
def _empty_board():
    return [[EMPTY] * SIZE for _ in range(SIZE)]


def _initial_board():
    board = _empty_board()
    for row in range(3):
        for col in range(SIZE):
            if (row + col) % 2 == 1:
                board[row][col] = BLACK_MAN
    for row in range(5, SIZE):
        for col in range(SIZE):
            if (row + col) % 2 == 1:
                board[row][col] = RED_MAN
    return board


def _board_ok(board):
    """True for a structurally valid 8x8 board of 0..4 on dark squares only."""
    if not isinstance(board, list) or len(board) != SIZE:
        return False
    for row, line in enumerate(board):
        if not isinstance(line, list) or len(line) != SIZE:
            return False
        for col, value in enumerate(line):
            if type(value) is not int or value not in (0, RED_MAN, RED_KING, BLACK_MAN, BLACK_KING):
                return False
            if value and (row + col) % 2 == 0:
                return False
    return True


def _safe_board(raw):
    """Defensive copy of an untrusted board; anything odd becomes empty."""
    board = _empty_board()
    if not isinstance(raw, list):
        return board
    for row in range(min(SIZE, len(raw))):
        line = raw[row]
        if not isinstance(line, list):
            continue
        for col in range(min(SIZE, len(line))):
            value = line[col]
            if type(value) is int and 1 <= value <= 4 and (row + col) % 2 == 1:
                board[row][col] = value
    return board


def _piece_side(piece):
    """Seat side (RED/BLACK) that owns *piece*, or 0 for an empty square."""
    if piece == RED_MAN or piece == RED_KING:
        return RED
    if piece == BLACK_MAN or piece == BLACK_KING:
        return BLACK
    return 0


def _is_king(piece):
    return piece == RED_KING or piece == BLACK_KING


def _piece_title(piece):
    return {
        RED_MAN: "红兵",
        RED_KING: "红王",
        BLACK_MAN: "黑兵",
        BLACK_KING: "黑王",
    }.get(piece, "棋子")


def _promo_row(side):
    return 0 if side == RED else SIZE - 1


def _would_promote(piece, side, to_row):
    return (not _is_king(piece)) and to_row == _promo_row(side)


def _side_piece_count(board, side):
    return sum(1 for line in board for value in line if _piece_side(value) == side)


def _pieces_summary(board):
    counts = {
        "red": {"men": 0, "kings": 0, "total": 0},
        "black": {"men": 0, "kings": 0, "total": 0},
    }
    for line in board:
        for value in line:
            if value == RED_MAN:
                counts["red"]["men"] += 1
            elif value == RED_KING:
                counts["red"]["kings"] += 1
            elif value == BLACK_MAN:
                counts["black"]["men"] += 1
            elif value == BLACK_KING:
                counts["black"]["kings"] += 1
    for side in ("red", "black"):
        counts[side]["total"] = counts[side]["men"] + counts[side]["kings"]
    return counts


def _cell_label(row, col):
    return f"第 {row + 1} 行第 {col + 1} 列"


def _coord_text(row, col):
    """Compact algebraic hint used next to the one-based row/column wording."""
    return f"{chr(97 + col)}{row + 1}"


def _int_or(value, default=0):
    return value if type(value) is int and value >= 0 else default


def _clamp_int(value, low, high, default=0):
    if type(value) is not int:
        return default
    return max(low, min(high, value))


def _clean_coord(value):
    """Return a fresh ``[row, col]`` for a valid coordinate, else ``None``."""
    if isinstance(value, (list, tuple)) and len(value) == 2:
        row, col = value
        if type(row) is int and type(col) is int and 0 <= row < SIZE and 0 <= col < SIZE:
            return [row, col]
    return None


def _payload_coord(value):
    """Tolerant action coordinate: ``[r, c]``, ``{"row": r, "col": c}`` or "d6"."""
    if isinstance(value, (list, tuple)) and len(value) == 2:
        row, col = value
        if type(row) is int and type(col) is int and 0 <= row < SIZE and 0 <= col < SIZE:
            return (row, col)
        return None
    if isinstance(value, dict):
        row, col = value.get("row"), value.get("col")
        if type(row) is int and type(col) is int and 0 <= row < SIZE and 0 <= col < SIZE:
            return (row, col)
        return None
    if isinstance(value, str):
        text = value.strip().lower()
        if len(text) == 2 and "a" <= text[0] <= "h" and "1" <= text[1] <= "8":
            return int(text[1]) - 1, ord(text[0]) - ord("a")
    return None


def _clean_seat_names(value):
    names = []
    if isinstance(value, (list, tuple)):
        for item in list(value)[:2]:
            names.append(item.strip() if isinstance(item, str) and item.strip() else "")
    while len(names) < 2:
        names.append("")
    return names


def _sanitize_chain(raw, board, side):
    """Return a safe copy of the active chain for *side*, or ``None``."""
    if not isinstance(raw, dict) or not _board_ok(board):
        return None
    seat = raw.get("seat")
    if type(seat) is not int or seat != side - 1:
        return None
    at = _clean_coord(raw.get("at"))
    if at is None or _piece_side(board[at[0]][at[1]]) != side:
        return None
    frm = _clean_coord(raw.get("from"))
    path = []
    if isinstance(raw.get("path"), list):
        for item in raw["path"][:32]:
            coord = _clean_coord(item)
            if coord is not None:
                path.append(coord)
    if not path or path[-1] != at:
        path = [list(at)]
    captured = []
    if isinstance(raw.get("captured"), list):
        for item in raw["captured"][:32]:
            coord = _clean_coord(item)
            if coord is not None:
                captured.append(coord)
    jumps = raw.get("jumps")
    if type(jumps) is not int or jumps < 1:
        jumps = len(captured) or 1
    return {
        "seat": seat,
        "at": list(at),
        "from": frm or path[0],
        "path": path,
        "captured": captured,
        "jumps": min(jumps, 32),
    }


def _sanitize_move(raw):
    """Return a safe public move/history record, or ``None``."""
    if not isinstance(raw, dict):
        return None
    seat = raw.get("seat")
    frm = _clean_coord(raw.get("from"))
    to = _clean_coord(raw.get("to"))
    if type(seat) is not int or seat not in (0, 1) or frm is None or to is None:
        return None
    captured = []
    if isinstance(raw.get("captured"), list):
        for item in raw["captured"][:32]:
            coord = _clean_coord(item)
            if coord is not None:
                captured.append(coord)
    path = []
    if isinstance(raw.get("path"), list):
        for item in raw["path"][:64]:
            coord = _clean_coord(item)
            if coord is not None:
                path.append(coord)
    if len(path) < 2 or path[0] != frm or path[-1] != to:
        path = [list(frm), list(to)]
    jumps = raw.get("jumps")
    if type(jumps) is not int or jumps < 0:
        jumps = len(captured)
    promoted = raw.get("promoted") is True
    chain = raw.get("chain") is True or len(path) > 2 or jumps > 1
    return {
        "seat": seat,
        "from": list(frm),
        "to": list(to),
        "path": path,
        "captured": captured,
        "promoted": promoted,
        "chain": bool(chain),
        "jumps": jumps,
    }


# ---------------------------------------------------------------------------
# Board-level step generation (one hop / one move at a time)
# ---------------------------------------------------------------------------
def _board_jumps(board, row, col, side):
    """Yield ``(to_row, to_col, over_row, over_col)`` for one jump."""
    piece = board[row][col]
    if _piece_side(piece) != side:
        return
    for dr, dc in _RC_DIRS:
        mid = board[row + dr][col + dc] if 0 <= row + dr < SIZE and 0 <= col + dc < SIZE else EMPTY
        if _piece_side(mid) == 0 or _piece_side(mid) == side:
            continue
        to_row, to_col = row + 2 * dr, col + 2 * dc
        if 0 <= to_row < SIZE and 0 <= to_col < SIZE and board[to_row][to_col] == EMPTY:
            yield to_row, to_col, row + dr, col + dc


def _board_steps(board, row, col, side):
    """Yield ``(to_row, to_col)`` for one non-capturing step."""
    piece = board[row][col]
    if _piece_side(piece) != side:
        return
    if _is_king(piece):
        dirs = _RC_DIRS
    elif side == RED:
        dirs = _RC_DIRS[:2]
    else:
        dirs = _RC_DIRS[2:]
    for dr, dc in dirs:
        to_row, to_col = row + dr, col + dc
        if 0 <= to_row < SIZE and 0 <= to_col < SIZE and board[to_row][to_col] == EMPTY:
            yield to_row, to_col


def _legal_steps(board, side, chain=None):
    """Every legal next action for *side*; jumps only while any jump exists.

    With an active *chain*, only that exact piece's further jumps are listed.
    Each item: ``from,to,capture,captured,promoted,seat``.
    """
    if not _board_ok(board) or side not in (RED, BLACK):
        return []
    steps = []
    for row in range(SIZE):
        for col in range(SIZE):
            piece = board[row][col]
            if _piece_side(piece) != side:
                continue
            for to_row, to_col, over_row, over_col in _board_jumps(board, row, col, side):
                steps.append({
                    "from": [row, col],
                    "to": [to_row, to_col],
                    "capture": True,
                    "captured": [[over_row, over_col]],
                    "promoted": _would_promote(piece, side, to_row),
                    "seat": side - 1,
                })
    if steps:
        if chain is not None:
            at = chain.get("at") if isinstance(chain, dict) else None
            steps = [step for step in steps if step["from"] == at and step["capture"]]
        return steps
    for row in range(SIZE):
        for col in range(SIZE):
            piece = board[row][col]
            if _piece_side(piece) != side:
                continue
            for to_row, to_col in _board_steps(board, row, col, side):
                steps.append({
                    "from": [row, col],
                    "to": [to_row, to_col],
                    "capture": False,
                    "captured": [],
                    "promoted": _would_promote(piece, side, to_row),
                    "seat": side - 1,
                })
    if chain is not None:
        # A chain can only ever continue with jumps; never fall back to a quiet move.
        return []
    return steps


def _jump_count_from(board, row, col, side):
    return sum(1 for _ in _board_jumps(board, row, col, side))


def _active_chain(data, side):
    """Sanitised active chain when it belongs to *side*, else ``None``."""
    if not isinstance(data, dict):
        return None
    board = data.get("board")
    raw = data.get("chain")
    if not _board_ok(board) or not isinstance(raw, dict):
        return None
    chain = _sanitize_chain(raw, board, side)
    if chain is None:
        return None
    at = chain["at"]
    if not list(_board_jumps(board, at[0], at[1], side)):
        return None
    return chain


# ---------------------------------------------------------------------------
# Bitboards + alpha-beta search (the AI)
# ---------------------------------------------------------------------------
# 32 playable squares, numbered row-major over the dark squares:
#   sq = row * 4 + col // 2   (only valid for dark cells, (row + col) % 2 == 1)
def _sq_to_rc(square):
    row, k = divmod(square, 4)
    return row, 2 * k + (1 if row % 2 == 0 else 0)


def _rc_to_sq(row, col):
    return row * 4 + col // 2


def _build_tables():
    jumps = []
    walks = []
    for square in range(32):
        row, col = _sq_to_rc(square)
        square_jumps = []
        square_walks = []
        for direction, (dr, dc) in enumerate(_RC_DIRS):
            nr, nc = row + dr, col + dc
            if 0 <= nr < SIZE and 0 <= nc < SIZE:
                near = _rc_to_sq(nr, nc)
                square_walks.append((direction, near, 1 << near))
                lr, lc = row + 2 * dr, col + 2 * dc
                if 0 <= lr < SIZE and 0 <= lc < SIZE:
                    land = _rc_to_sq(lr, lc)
                    square_jumps.append((near, land, 1 << near, 1 << land))
        jumps.append(tuple(square_jumps))
        walks.append(tuple(square_walks))
    return tuple(jumps), tuple(walks)


_JUMPS, _WALKS = _build_tables()


def _to_bits(board):
    """Encode a public board as ``(red, red_kings, black, black_kings)``."""
    red = red_kings = black = black_kings = 0
    for row in range(SIZE):
        line = board[row]
        for col in range(SIZE):
            value = line[col]
            if value == EMPTY:
                continue
            bit = 1 << _rc_to_sq(row, col)
            if value == RED_MAN:
                red |= bit
            elif value == RED_KING:
                red |= bit
                red_kings |= bit
            elif value == BLACK_MAN:
                black |= bit
            elif value == BLACK_KING:
                black |= bit
                black_kings |= bit
    return red, red_kings, black, black_kings


def _jump_turns(frm, cur, king, captured, opp_left, own_static, promo_row, moves, first_landing):
    """Depth-first enumeration of one piece's complete multiple jumps."""
    extended = False
    for over, land, over_bit, land_bit in _JUMPS[cur]:
        if not (opp_left & over_bit):
            continue
        if (own_static | opp_left) & land_bit:
            continue
        extended = True
        new_cap = captured | over_bit
        landing = land if first_landing < 0 else first_landing
        if not king and (land >> 2) == promo_row:
            # Crowning ends the move at once, even if the new king could jump on.
            moves.append((frm, land, new_cap, True, landing))
            continue
        _jump_turns(frm, land, king, new_cap, opp_left ^ over_bit, own_static,
                    promo_row, moves, landing)
    if not extended and captured:
        moves.append((frm, cur, captured, False, first_landing))


def _gen_turns_side(own, own_k, opp, side):
    """All legal complete turns for *side*: ``(from, to, captured, promoted, first_to)``."""
    promo_row = 0 if side == RED else 7
    moves = []
    bits = own
    while bits:
        lsb = bits & -bits
        frm = lsb.bit_length() - 1
        bits ^= lsb
        _jump_turns(frm, frm, bool(own_k & lsb), 0, opp, own ^ lsb,
                    promo_row, moves, -1)
    if moves:
        return moves
    forward = (0, 1) if side == RED else (2, 3)
    occupied = own | opp
    bits = own
    while bits:
        lsb = bits & -bits
        frm = lsb.bit_length() - 1
        bits ^= lsb
        king = bool(own_k & lsb)
        for direction, to, to_bit in _WALKS[frm]:
            if not king and direction not in forward:
                continue
            if occupied & to_bit:
                continue
            promoted = (not king) and (to >> 2) == promo_row
            moves.append((frm, to, 0, promoted, to))
    return moves


def _gen_turns(red, red_k, black, black_k, side):
    if side == RED:
        return _gen_turns_side(red, red_k, black, RED)
    return _gen_turns_side(black, black_k, red, BLACK)


def _apply_turn(red, red_k, black, black_k, side, move):
    """Apply a complete turn tuple to bitboards; returns the new four ints."""
    frm, to, captured, promoted = move[0], move[1], move[2], move[3]
    frm_bit = 1 << frm
    to_bit = 1 << to
    if side == RED:
        king = bool(red_k & frm_bit)
        red = (red ^ frm_bit) | to_bit
        red_k &= ~frm_bit
        if king or promoted:
            red_k |= to_bit
        black &= ~captured
        black_k &= ~captured
    else:
        king = bool(black_k & frm_bit)
        black = (black ^ frm_bit) | to_bit
        black_k &= ~frm_bit
        if king or promoted:
            black_k |= to_bit
        red &= ~captured
        red_k &= ~captured
    return red, red_k, black, black_k


def _build_pos_tables():
    advance = (0, 3, 7, 12, 18, 26, 38, 0)
    red_man = [0] * 32
    king = [0] * 32
    for square in range(32):
        row, col = _sq_to_rc(square)
        steps = 7 - row
        bonus = advance[steps] if 0 <= steps < 7 else 0
        if steps >= 3 and col in (0, 7):
            bonus += 5           # a safely advanced edge man is hard to catch
        if steps >= 1 and 2 <= col <= 5:
            bonus += 4           # central men keep more options
        if row == 7:
            bonus += 6           # home-row guards stop enemy kings
        red_man[square] = bonus
        if 2 <= col <= 5:
            king[square] = 8 + (2 if 2 <= row <= 5 else 0)
        elif col in (0, 7):
            king[square] = 3 + (2 if 2 <= row <= 5 else 0)
        else:
            king[square] = 5 + (2 if 2 <= row <= 5 else 0)
    red_man = tuple(red_man)
    black_man = []
    for square in range(32):
        row, col = _sq_to_rc(square)
        black_man.append(red_man[_rc_to_sq(7 - row, 7 - col)])
    return red_man, tuple(black_man), tuple(king)


_RED_MAN_POS, _BLACK_MAN_POS, _KING_POS = _build_pos_tables()


def _eval_bits(red, red_k, black, black_k, side):
    """Static score from the side-to-move's point of view."""
    red_men = red & ~red_k
    black_men = black & ~black_k
    score = (MAN_VALUE * (red_men.bit_count() - black_men.bit_count())
             + KING_VALUE * (red_k.bit_count() - black_k.bit_count()))
    bits = red_men
    while bits:
        lsb = bits & -bits
        score += _RED_MAN_POS[lsb.bit_length() - 1]
        bits ^= lsb
    bits = red_k
    while bits:
        lsb = bits & -bits
        score += _KING_POS[lsb.bit_length() - 1]
        bits ^= lsb
    bits = black_men
    while bits:
        lsb = bits & -bits
        score -= _BLACK_MAN_POS[lsb.bit_length() - 1]
        bits ^= lsb
    bits = black_k
    while bits:
        lsb = bits & -bits
        score -= _KING_POS[lsb.bit_length() - 1]
        bits ^= lsb
    # Tiny tempo bonus: having the move is worth a fraction of a man.
    return (score if side == RED else -score) + 2


class _SearchAbort(Exception):
    """Raised internally when the node budget or the soft time limit is spent."""


class _Search:
    __slots__ = ("nodes", "node_limit", "deadline")

    def __init__(self, node_limit, deadline):
        self.nodes = 0
        self.node_limit = node_limit
        self.deadline = deadline

    def _tick(self):
        self.nodes += 1
        if self.nodes >= self.node_limit:
            raise _SearchAbort
        if (self.nodes & 255) == 0:
            if time.monotonic() >= self.deadline:
                raise _SearchAbort
            # The search runs in a worker thread; a tiny yield lets the event
            # loop (HTTP polling/chat) keep breathing on GIL-hungry platforms.
            time.sleep(0.0005)

    def negamax(self, red, red_k, black, black_k, side, depth, alpha, beta, ply, ext):
        self._tick()
        moves = _gen_turns(red, red_k, black, black_k, side)
        if not moves:
            return -WIN_SCORE + ply
        capturing = bool(moves[0][2])
        if depth <= 0:
            # Forced captures are searched out (quiescence), otherwise evaluate.
            if capturing and ext < AI_QUIESCENCE:
                ext += 1
            else:
                return _eval_bits(red, red_k, black, black_k, side)
        if capturing and len(moves) > 1:
            moves.sort(key=lambda item: item[2].bit_count(), reverse=True)
        best = -_INF
        for move in moves:
            nr, nrk, nb, nbk = _apply_turn(red, red_k, black, black_k, side, move)
            score = -self.negamax(nr, nrk, nb, nbk, BLACK if side == RED else RED, depth - 1,
                                  -beta, -alpha, ply + 1, ext)
            if score > best:
                best = score
                if score > alpha:
                    alpha = score
                    if alpha >= beta:
                        break
        return best


def _choose_turn_bits(red, red_k, black, black_k, side, *, rng=None,
                      max_depth=None, node_limit=None, time_limit=None, root_from=None):
    """Iterative-deepening alpha-beta from a bitboard position.

    Returns ``(move, score, nodes)``; ``move`` is the 5-tuple from
    :func:`_gen_turns` (or ``None`` when the side has no legal turn).  Root
    moves are shuffled with *rng* so exactly equal choices are broken randomly.
    """
    turns = _gen_turns(red, red_k, black, black_k, side)
    if root_from is not None:
        turns = [item for item in turns if item[0] == root_from]
    if not turns:
        return None, 0, 0
    seen = set()
    unique = []
    for item in turns:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    turns = unique
    if rng is not None:
        rng.shuffle(turns)
    if len(turns) == 1:
        # A forced move needs no search at all (this is common mid-chain).
        return turns[0], 0, 0

    max_depth = AI_SEARCH_DEPTH if max_depth is None else max(1, int(max_depth))
    node_limit = AI_NODE_LIMIT if node_limit is None else max(1, int(node_limit))
    time_limit = AI_TIME_LIMIT if time_limit is None else max(0.001, float(time_limit))
    search = _Search(node_limit, time.monotonic() + time_limit)

    best_move = turns[0]
    best_score = 0
    ordered = list(turns)
    try:
        for depth in range(1, max_depth + 1):
            alpha = -_INF
            local_best = None
            local_score = -_INF
            for move in ordered:
                nr, nrk, nb, nbk = _apply_turn(red, red_k, black, black_k, side, move)
                score = -search.negamax(nr, nrk, nb, nbk, BLACK if side == RED else RED, depth - 1,
                                        -_INF, -alpha, 1, 0)
                if score > local_score:
                    local_score = score
                    local_best = move
                if score > alpha:
                    alpha = score
            if local_best is not None:
                best_move, best_score = local_best, local_score
                if local_best in ordered:
                    ordered.remove(local_best)
                    ordered.insert(0, local_best)
            if best_score >= WIN_SCORE - 1000:
                break
    except _SearchAbort:
        pass
    return best_move, best_score, search.nodes


def _choose_first_step(board, side, chain_at=None, rng=None,
                       max_depth=None, node_limit=None, time_limit=None):
    """Pick the first hop of the AI's best complete turn.

    Returns ``(from_rc, to_rc, score, nodes)`` or ``None`` when no legal turn
    exists.  Pure function: the board is never modified.
    """
    red, red_k, black, black_k = _to_bits(board)
    root_from = _rc_to_sq(chain_at[0], chain_at[1]) if chain_at is not None else None
    move, score, nodes = _choose_turn_bits(
        red, red_k, black, black_k, side, rng=rng, max_depth=max_depth,
        node_limit=node_limit, time_limit=time_limit, root_from=root_from)
    if move is None:
        return None
    return _sq_to_rc(move[0]), _sq_to_rc(move[4]), score, nodes


# ---------------------------------------------------------------------------
# The game
# ---------------------------------------------------------------------------
class CheckersGame(Game):
    companion_speech = True
    player_roles = {
        "human": "用户玩家执红方（下方），先手",
        "ai": "你，AI伙伴执黑方（上方），后手",
    }
    name = "西洋跳棋"
    short_name = "跳棋"
    aliases = {
        "checkers", "draughts", "english draughts", "american checkers",
        "跳棋", "西洋跳棋", "美式跳棋", "英式跳棋", "checker",
    }
    description = "斜走、跳吃、升王，把对方吃光或逼进死路。"
    icon = "跳"
    category = BOARD_GAMES
    duration = "5–10 分钟"
    web_script = "games/checkers.js"
    quick_messages = (
        ("这步怎么样？", "你觉得我刚才这一步怎么样？"),
        ("教我想想", "能教我怎么看眼前的跳棋局面吗？先聊思路，别替我走子。"),
        ("别放水哦", "认真一点，别故意让我，我想好好下一局。"),
        ("跳棋小课堂", "用几句话讲讲西洋跳棋的必吃、连跳和升王规则吧。"),
    )

    # Search budget: iterative deepening stops at SEARCH_DEPTH, when the node
    # budget is spent, or when the soft time limit expires.  Typical replies
    # stay comfortably below a second and always run off the event loop.
    SEARCH_DEPTH = AI_SEARCH_DEPTH
    NODE_LIMIT = AI_NODE_LIMIT
    TIME_LIMIT = AI_TIME_LIMIT
    AI_DELAY = AI_DELAY
    CHAIN_AI_DELAY = CHAIN_AI_DELAY

    # ------------------------------------------------------------------- pvp
    @staticmethod
    def _is_pvp(data):
        """Whether this room is a two-seat PvP match (core injects ``pvp``)."""
        return isinstance(data, dict) and bool(data.get("pvp"))

    @classmethod
    def _seat_names(cls, data):
        """Human-readable names for seat 0 (red) and seat 1 (black)."""
        names = _clean_seat_names(data.get("seat_names") if isinstance(data, dict) else None)
        return [names[0] or "玩家 1", names[1] or "玩家 2"]

    # -------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        """Fresh red-first position; accepts ``pvp``/``seat_names`` from config."""
        data = {
            "board": _initial_board(),
            "next": "human",
            "status": "playing",
            "outcome": "",
            "finished": False,
            "end_reason": "",
            "chain": None,
            "turn": None,
            "last_move": None,
            "recent_moves": [],
            "move_count": 0,
            "capture_count": 0,
            "no_progress": 0,
        }
        if isinstance(config, dict) and config.get("pvp"):
            names = _clean_seat_names(config.get("seat_names"))
            data["pvp"] = True
            data["seat_names"] = [names[0] or "玩家 1", names[1] or "玩家 2"]
        return data

    def restart(self, config, rng, previous_view):
        """New game; PvP marker and both seat names survive a rematch."""
        data = self.start(config, rng)
        previous = previous_view if isinstance(previous_view, dict) else {}
        config_names = _clean_seat_names(config.get("seat_names") if isinstance(config, dict) else None)
        previous_names = _clean_seat_names(previous.get("seat_names"))
        if data.get("pvp"):
            # A PvP config won: keep the previous real names only when the
            # config itself did not carry any (start filled placeholder names).
            if not any(config_names) and any(previous_names):
                data["seat_names"] = [previous_names[0] or "玩家 1", previous_names[1] or "玩家 2"]
        elif previous.get("pvp"):
            data["pvp"] = True
            data["seat_names"] = [previous_names[0] or "玩家 1", previous_names[1] or "玩家 2"]
        return data

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "认输"}

    # ------------------------------------------------------------------- text
    def opening(self, data):
        if self._is_pvp(data):
            first, second = self._seat_names(data)
            return Turn(
                f"双人西洋跳棋开始：{first} 执红方（下方）先手，{second} 执黑方（上方）后手。"
                "8×8 棋盘上只在深色格走子：兵斜向前一步，吃子可以向前或向后跳；"
                "有吃子机会必须吃，连跳要把同一枚棋子的路走完。"
                "兵到最底线立刻升王，升王这一步就结束（即使王还能再跳）；王是短王，四个斜向各走一步。"
                "轮到谁没有合法着法谁就输，吃光对方也赢；连续 40 个半回合没有吃子也没有升王判和。"
                f"{first}，请先走。",
                generated=True,
            )
        return Turn(
            "来下西洋跳棋吧！你执红方（下方）先手，我执黑方（上方）后手。"
            "8×8 棋盘上只在深色格走子：兵斜向前一步，吃子可以向前或向后跳；"
            "有吃子机会必须吃，连跳要把同一枚棋子的路走完。"
            "兵到最底线立刻升王，升王这一步就结束（即使王还能再跳）；王是短王，四个斜向各走一步。"
            "轮到谁没有合法着法谁就输，吃光对方也赢；连续 40 个半回合没有吃子也没有升王判和。"
            "你先请。"
        )

    def instructions(self, data):
        if self._is_pvp(data):
            first, second = self._seat_names(data)
            return (
                f"西洋跳棋（English draughts / 美式跳棋，8×8，短王规则）双人对战："
                f"{first} 执红方（下方，席 0）先手，{second} 执黑方（上方，席 1）后手。"
                "只在 (行+列) 为奇数的深色格走子，行 1–8 从上到下、列 1–8 从左到右。"
                "兵每次斜向前走一格，吃子时隔着一枚对方棋子跳到其后方的空格，向前向后都可以；"
                "有吃子机会必须吃子，不能走普通步；连续吃子时同一枚棋子必须继续跳，直到不能再吃或升王，期间不能换子。"
                "兵到达对方底线立即升王，且升王这一手立刻结束（即使王还能继续跳）。"
                "王（短王）可以向四个斜向各走一格，也按同样方式隔子跳吃，不能沿斜线走多格。"
                "轮到自己时没有任何合法着法就输，吃光对方也赢；连续 40 个半回合（双方各走一步算 2 个）"
                "没有吃子也没有升王，判为和棋。点自己的棋子选中，再点发亮的落点落子；连跳时棋子被锁定，继续点落点走完即可。"
            )
        return (
            "西洋跳棋（English draughts / 美式跳棋，8×8，短王规则）：你执红方（下方）先手，"
            "伙伴执黑方（上方）后手。只在 (行+列) 为奇数的深色格走子，行 1–8 从上到下、列 1–8 从左到右。"
            "兵每次斜向前走一格，吃子时隔着一枚对方棋子跳到其后方的空格，向前向后都可以；"
            "有吃子机会必须吃子，不能走普通步；连续吃子时同一枚棋子必须继续跳，直到不能再吃或升王，期间不能换子。"
            "兵到达对方底线立即升王，且升王这一手立刻结束（即使王还能继续跳）。"
            "王（短王）可以向四个斜向各走一格，也按同样方式隔子跳吃，不能沿斜线走多格。"
            "轮到自己时没有任何合法着法就输，吃光对方也赢；连续 40 个半回合（双方各走一步算 2 个）"
            "没有吃子也没有升王，判为和棋。点自己的棋子选中，再点发亮的落点落子；连跳时棋子被锁定，继续点落点走完即可。"
        )

    # ---------------------------------------------------------------- parsing
    @staticmethod
    def parse_action(text):
        """Return ``((from_row, from_col), (to_row, to_col))`` or ``None``.

        Accepts a dict or a JSON string shaped like
        ``{"action": "move", "from": [r, c], "to": [r, c]}``.  ``action`` may
        be omitted; coordinates may also be ``{"row": r, "col": c}`` or a
        compact algebraic string such as ``"d6"`` (column a-h, row 1-8 from
        the top).  Booleans, floats and strings like ``"3"`` are refused.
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
            if not isinstance(action, str) or action.strip().lower() not in ("move", "step"):
                return None
        frm = _payload_coord(raw.get("from"))
        to = _payload_coord(raw.get("to"))
        if frm is None or to is None:
            return None
        return frm, to

    @staticmethod
    def legal_steps(board, side, chain=None):
        """Public helper: every currently legal step for RED/BLACK."""
        return _legal_steps(board, side, chain)

    @staticmethod
    def _find_step(steps, frm, to):
        for step in steps:
            if (step["from"][0] == frm[0] and step["from"][1] == frm[1]
                    and step["to"][0] == to[0] and step["to"][1] == to[1]):
                return step
        return None

    # ------------------------------------------------------------- turn helpers
    def _actor_word(self, data, side):
        if self._is_pvp(data):
            return self._seat_names(data)[side - 1]
        return "你" if side == RED else "我"

    def _compose_turn_text(self, data, info, side):
        """Chinese narration for one accepted hop, including chain/end state."""
        step = info["step"]
        piece = info["piece"]
        frm_row, frm_col = step["from"]
        to_row, to_col = step["to"]
        pvp = self._is_pvp(data)
        actor = self._actor_word(data, side)
        text = (f"{actor}把自己的{_piece_title(piece)}"
                f"从{_cell_label(frm_row, frm_col)}"
                f"{'跳到' if step['capture'] else '走到'}{_cell_label(to_row, to_col)}")
        if step["capture"]:
            over_row, over_col = step["captured"][0]
            text += f"，吃掉{_piece_title(info.get('captured_piece', EMPTY))}（{_cell_label(over_row, over_col)}）"
        text += "。"
        if step["promoted"]:
            text += "兵到达底线，立即升王；升王后这一步就结束。"
        turn = info["turn"]
        if info["continues"]:
            if pvp:
                text += f"这枚棋子还能继续跳（已连跳 {turn['jumps']} 次），请接着把连跳走完。"
            elif side == RED:
                text += (f"这枚棋子还能继续跳（已连跳 {turn['jumps']} 次），先把连跳走完："
                         f"从{_cell_label(to_row, to_col)}继续跳吃。")
            else:
                text += "我还能接着跳。"
            return text
        if data.get("finished"):
            outcome = data.get("outcome", "")
            reason = data.get("end_reason", "")
            if outcome == "user_won":
                tail = (f"{self._seat_names(data)[0]}（红方）赢下这局！" if pvp else "你赢下这局！")
            elif outcome == "bot_won":
                tail = (f"{self._seat_names(data)[1]}（黑方）赢下这局！" if pvp else "我赢下这局。")
            elif outcome == "draw":
                tail = "连续 40 个半回合没有吃子也没有升王，这局判和。"
            else:
                tail = "这局结束了。"
            if reason == "captured_all":
                tail += "对方的棋子已经被吃光了。"
            elif reason == "no_moves":
                tail += "对方已经没有合法着法了。"
            if turn.get("jumps", 0) > 1:
                tail = f"连跳完成，这一手共吃 {len(turn.get('captured', []))} 枚。" + tail
            return text + tail + "点“再来一局”可以重新开始。"
        other = BLACK if side == RED else RED
        if pvp:
            turn_word = f"轮到{self._seat_names(data)[other - 1]}。"
        else:
            turn_word = "轮到我想一想。" if other == BLACK else "轮到你了。"
        if turn.get("jumps", 0) > 1:
            text += f"连跳完成，这一手共吃 {len(turn.get('captured', []))} 枚。"
        return text + turn_word

    # ------------------------------------------------------------- apply / finish
    @staticmethod
    def _copy_turn(turn):
        return {
            "seat": turn["seat"],
            "from": list(turn["from"]),
            "to": list(turn["to"]),
            "path": [list(sq) for sq in turn.get("path", [])],
            "captured": [list(sq) for sq in turn.get("captured", [])],
            "promoted": bool(turn.get("promoted")),
            "chain": bool(turn.get("chain")),
            "jumps": _int_or(turn.get("jumps"), 0),
        }

    def _set_terminal(self, data, outcome, reason):
        data["status"] = outcome
        data["outcome"] = outcome
        data["finished"] = True
        data["next"] = "finished"
        data["chain"] = None
        data["turn"] = None
        data["end_reason"] = reason

    def _resolve_turn(self, data, side):
        """Finish a completed half-move: win, forty-move draw, or pass the turn."""
        board = data["board"]
        opponent = BLACK if side == RED else RED
        winner_outcome = "user_won" if side == RED else "bot_won"
        if _side_piece_count(board, opponent) == 0:
            self._set_terminal(data, winner_outcome, "captured_all")
            return
        if not _legal_steps(board, opponent, None):
            self._set_terminal(data, winner_outcome, "no_moves")
            return
        if _int_or(data.get("no_progress"), 0) >= DRAW_HALF_MOVES:
            self._set_terminal(data, "draw", "forty_moves")
            return
        data["next"] = "ai" if opponent == BLACK else "human"
        data["status"] = "playing"
        data["outcome"] = ""
        data["finished"] = False
        data["end_reason"] = ""

    def _apply_step(self, data, step):
        """Apply one validated legal step; update counters, chain and history."""
        side = RED if step["seat"] == 0 else BLACK
        board = data["board"]
        frm_row, frm_col = step["from"]
        to_row, to_col = step["to"]
        piece = board[frm_row][frm_col]
        captured = step["captured"]
        captured_piece = board[captured[0][0]][captured[0][1]] if captured else EMPTY
        promoted = bool(step["promoted"])
        in_chain = isinstance(data.get("chain"), dict) and data["chain"].get("seat") == step["seat"]

        for over_row, over_col in captured:
            board[over_row][over_col] = EMPTY
        board[frm_row][frm_col] = EMPTY
        if promoted:
            board[to_row][to_col] = RED_KING if side == RED else BLACK_KING
        else:
            board[to_row][to_col] = piece

        cap_count = len(captured)
        data["capture_count"] = _int_or(data.get("capture_count"), 0) + cap_count

        existing_turn = data.get("turn")
        if in_chain and isinstance(existing_turn, dict) and existing_turn.get("seat") == step["seat"]:
            turn = existing_turn
            turn["to"] = [to_row, to_col]
            turn["path"] = [list(sq) for sq in turn.get("path", [])] + [[to_row, to_col]]
            turn["captured"] = [list(sq) for sq in turn.get("captured", [])] + [list(sq) for sq in captured]
            turn["jumps"] = _int_or(turn.get("jumps"), 0) + (1 if cap_count else 0)
            turn["promoted"] = bool(turn.get("promoted")) or promoted
            turn["chain"] = True
        else:
            turn = {
                "seat": step["seat"],
                "from": [frm_row, frm_col],
                "to": [to_row, to_col],
                "path": [[frm_row, frm_col], [to_row, to_col]],
                "captured": [list(sq) for sq in captured],
                "promoted": promoted,
                "chain": False,
                "jumps": 1 if cap_count else 0,
            }
        data["turn"] = turn

        continues = (cap_count > 0 and not promoted
                     and bool(list(_board_jumps(board, to_row, to_col, side))))
        if continues:
            turn["chain"] = True
            data["chain"] = {
                "seat": step["seat"],
                "at": [to_row, to_col],
                "from": list(turn["from"]),
                "path": [list(sq) for sq in turn.get("path", [])],
                "captured": [list(sq) for sq in turn.get("captured", [])],
                "jumps": _int_or(turn.get("jumps"), 1),
            }
            data["last_move"] = self._copy_turn(turn)
            data["finished"] = False
            data["outcome"] = ""
            data["end_reason"] = ""
            return {
                "step": step, "piece": piece, "captured_piece": captured_piece,
                "continues": True, "turn": self._copy_turn(turn),
            }

        # Turn complete.
        turn["chain"] = _int_or(turn.get("jumps"), 0) > 1 or len(turn.get("path", [])) > 2
        data["chain"] = None
        data["turn"] = None
        data["move_count"] = _int_or(data.get("move_count"), 0) + 1
        if cap_count or promoted:
            data["no_progress"] = 0
        else:
            data["no_progress"] = _int_or(data.get("no_progress"), 0) + 1
        last = self._copy_turn(turn)
        data["last_move"] = last
        recent = data.get("recent_moves")
        recent = list(recent) if isinstance(recent, list) else []
        recent.append(self._copy_turn(turn))
        data["recent_moves"] = recent[-RECENT_LIMIT:]
        self._resolve_turn(data, side)
        return {
            "step": step, "piece": piece, "captured_piece": captured_piece,
            "continues": False, "turn": self._copy_turn(turn),
        }

    def _no_moves_turn(self, data, side):
        """Terminal Turn for a side that starts its turn with no legal move."""
        board = data["board"]
        opponent = BLACK if side == RED else RED
        opponent_left = _side_piece_count(board, opponent)
        own_left = _side_piece_count(board, side)
        reason = "captured_all" if (opponent_left == 0 or own_left == 0) else "no_moves"
        outcome = "bot_won" if side == RED else "user_won"
        self._set_terminal(data, outcome, reason)
        if self._is_pvp(data):
            names = self._seat_names(data)
            text = (f"{names[side - 1]}没有合法着法了，这局由{names[opponent - 1]}赢下！"
                    "点“再来一局”可以重新开始。")
        elif side == RED:
            text = "你这边没有合法着法了，这局由我拿下。点“再来一局”可以重新开始。"
        else:
            text = "我这边没有合法着法了，你赢下这局！点“再来一局”可以重新开始。"
        return Turn(text, "relaxed", True, outcome, generated=True)

    def _illegal_reason(self, data, side, frm_row, frm_col, to_row, to_col, steps):
        """Explain why a well-formed payload is not a legal step (read-only)."""
        board = data["board"]
        piece = board[frm_row][frm_col]
        color = "红方" if side == RED else "黑方"
        capturing = any(step["capture"] for step in steps)
        from_steps = [step for step in steps
                      if step["from"][0] == frm_row and step["from"][1] == frm_col]
        if capturing:
            if not from_steps:
                cap = steps[0]["from"]
                return Turn(
                    f"有吃子机会，必须吃子：这一手只能跳吃，可以先用第 {cap[0] + 1} 行第 {cap[1] + 1} 列的棋子。",
                    generated=True,
                )
            spots = "、".join(f"第 {step['to'][0] + 1} 行第 {step['to'][1] + 1} 列"
                             for step in from_steps[:4])
            return Turn(
                f"有吃子机会，必须吃子：第 {frm_row + 1} 行第 {frm_col + 1} 列的棋子这步只能跳到{spots}，"
                "不能走普通步。",
                generated=True,
            )
        dr, dc = to_row - frm_row, to_col - frm_col
        if dr == 0 and dc == 0:
            return Turn("起点和终点是同一格，换一个落点吧。", generated=True)
        if abs(dr) != abs(dc):
            return Turn("只能斜着走：兵每次向前斜走一格，王可以沿四个斜向各走一格。", generated=True)
        if abs(dr) == 1:
            if not _is_king(piece) and dr != (-1 if side == RED else 1):
                return Turn("兵不能后退，只能斜向前走一格；吃子时才可以向前或向后跳。", generated=True)
            return Turn(f"第 {to_row + 1} 行第 {to_col + 1} 列已经有棋子了，不能走到那里。", generated=True)
        if abs(dr) == 2:
            mid_row, mid_col = (frm_row + to_row) // 2, (frm_col + to_col) // 2
            middle = board[mid_row][mid_col]
            if _piece_side(middle) == 0:
                if _is_king(piece):
                    return Turn("这里的王是短王：只能沿斜向走一格，或隔一枚对方棋子跳吃，不能连走多格。",
                                generated=True)
                return Turn("跳吃必须隔着一枚对方棋子，中间那一格是空的。", generated=True)
            if _piece_side(middle) == side:
                return Turn("不能跳过自己的棋子。", generated=True)
            return Turn(f"第 {to_row + 1} 行第 {to_col + 1} 列不是空位，跳不过去。", generated=True)
        if _is_king(piece):
            return Turn("这里的王是短王：只能沿斜向走一格，或隔一枚对方棋子跳吃，不能连走多格。", generated=True)
        return Turn("兵一次只能斜向前走一格，或者隔一枚对方棋子跳吃。", generated=True)

    # ------------------------------------------------------------------ advance
    def advance(self, data, text, rng):
        """Apply one legal submitted hop.  Illegal payloads never mutate state."""
        if not isinstance(data, dict) or not _board_ok(data.get("board")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", generated=True)
        status = data.get("status", "playing")
        if status != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        pvp = self._is_pvp(data)
        side_name = data.get("next")
        if side_name not in SIDES:
            return Turn("当前轮到哪一方还不明确，请刷新后再试。", generated=True)
        if not pvp and side_name != "human":
            return Turn("等我走完这一手，就轮到你了。", generated=True)
        side = RED if side_name == "human" else BLACK
        board = data["board"]
        chain = _active_chain(data, side)
        steps = _legal_steps(board, side, chain)
        if not steps and chain is None:
            # A hand-built or legacy position where the side to move is stuck.
            return self._no_moves_turn(data, side)
        parsed = self.parse_action(text)
        if parsed is None:
            return Turn(
                "这一步没看懂。点自己的棋子再点发亮的落点；也支持 "
                '{"action":"move","from":[行,列],"to":[行,列]}（坐标从 0 开始）。',
                generated=True,
            )
        (frm_row, frm_col), (to_row, to_col) = parsed
        piece = board[frm_row][frm_col]
        if piece == EMPTY:
            return Turn(f"第 {frm_row + 1} 行第 {frm_col + 1} 列没有棋子，换一枚自己的棋子吧。", generated=True)
        if _piece_side(piece) != side:
            color = "红方" if side == RED else "黑方"
            return Turn(
                f"现在轮到{color}走子，第 {frm_row + 1} 行第 {frm_col + 1} 列的不是{color}的棋子。",
                generated=True,
            )
        target = self._find_step(steps, (frm_row, frm_col), (to_row, to_col))
        if target is None:
            if chain is not None:
                if [frm_row, frm_col] != chain["at"]:
                    at = chain["at"]
                    return Turn(
                        "这枚棋子还能继续跳，先把连跳走完："
                        f"从第 {at[0] + 1} 行第 {at[1] + 1} 列继续跳吃，不能换别的棋子。",
                        generated=True,
                    )
                return Turn(
                    f"连跳还没走完：请把第 {frm_row + 1} 行第 {frm_col + 1} 列的这枚棋子跳到发亮的落点继续跳吃，"
                    "不能停下来改走普通步。",
                    generated=True,
                )
            return self._illegal_reason(data, side, frm_row, frm_col, to_row, to_col, steps)
        info = self._apply_step(data, target)
        finished = bool(data.get("finished"))
        outcome = data.get("outcome", "") if finished else ""
        return Turn(self._compose_turn_text(data, info, side), "playful", finished, outcome, generated=True)

    # ---------------------------------------------------------------------- AI
    def ai_delay(self, data):
        if not isinstance(data, dict) or self._is_pvp(data):
            return None
        if data.get("status", "playing") != "playing" or data.get("next") != "ai":
            return None
        if isinstance(data.get("chain"), dict):
            return self.CHAIN_AI_DELAY
        return self.AI_DELAY

    async def ai_turn(self, data, rng, speak):
        """Play one hop for the companion; a chain keeps ``next == "ai"``."""
        if not isinstance(data, dict) or self._is_pvp(data):
            return Turn("双人对战由两位玩家轮流走子，不需要自动代走。", generated=True)
        if not _board_ok(data.get("board")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", generated=True)
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        if data.get("next") != "ai":
            return Turn("轮到你了：点自己的棋子，再点发亮的落点。", generated=True)
        board = data["board"]
        chain = _active_chain(data, BLACK)
        steps = _legal_steps(board, BLACK, chain)
        if not steps:
            return self._no_moves_turn(data, BLACK)

        seed = None
        if rng is not None and hasattr(rng, "randrange"):
            try:
                seed = rng.randrange(1 << 30)
            except Exception:  # pragma: no cover - exotic rng stand-ins
                seed = None
        board_copy = [line[:] for line in board]
        chain_at = chain["at"] if chain else None
        try:
            picked = await asyncio.to_thread(
                _choose_first_step, board_copy, BLACK, chain_at,
                None if seed is None else random.Random(seed),
                self.SEARCH_DEPTH, self.NODE_LIMIT, self.TIME_LIMIT)
        except Exception:  # pragma: no cover - a search bug must never trap the room
            picked = None
        step = None
        if picked is not None:
            step = self._find_step(steps, picked[0], picked[1])
        if step is None:
            # Search is local, but a legal fallback keeps the game playable.
            if chain is not None:
                step = next((item for item in steps if item["capture"]), steps[0])
            else:
                captures = [item for item in steps if item["capture"]]
                step = captures[0] if captures else steps[0]
        info = self._apply_step(data, step)
        finished = bool(data.get("finished"))
        outcome = data.get("outcome", "") if finished else ""
        return Turn(self._compose_turn_text(data, info, BLACK), "playful", finished, outcome, generated=True)

    # -------------------------------------------------------------------- hint
    def _hint_sentence(self, data, side, step, chain):
        board = data["board"]
        frm_row, frm_col = step["from"]
        to_row, to_col = step["to"]
        piece = board[frm_row][frm_col]
        pvp = self._is_pvp(data)
        prefix = f"提示：{self._seat_names(data)[side - 1]}，" if pvp else "提示："
        where_from = f"第 {frm_row + 1} 行第 {frm_col + 1} 列（{_coord_text(frm_row, frm_col)}）"
        where_to = f"第 {to_row + 1} 行第 {to_col + 1} 列（{_coord_text(to_row, to_col)}）"
        if chain is not None:
            lead = "这枚棋子还要继续跳："
        else:
            lead = ""
        if step["capture"]:
            over_row, over_col = step["captured"][0]
            text = (f"{prefix}{lead}把{where_from}的{_piece_title(piece)}跳到{where_to}，"
                    f"吃掉{_piece_title(board[over_row][over_col])}（第 {over_row + 1} 行第 {over_col + 1} 列）。")
        else:
            text = f"{prefix}{lead}把{where_from}的{_piece_title(piece)}走到{where_to}。"
        if step["promoted"]:
            text += "这枚兵到达底线会立即升王，这一手就结束（即使王还能再跳）。"
            return text
        if step["capture"]:
            # Would the same piece have to keep jumping after this hop?
            probe = [line[:] for line in board]
            over_row, over_col = step["captured"][0]
            probe[over_row][over_col] = EMPTY
            probe[frm_row][frm_col] = EMPTY
            probe[to_row][to_col] = piece
            if list(_board_jumps(probe, to_row, to_col, side)):
                text += "跳完这一手后这枚棋子还要继续连跳，按提示接着走完。"
        return text

    def hint(self, data):
        """Read-only suggestion for the side to move (coordinates + best step)."""
        if not isinstance(data, dict) or not _board_ok(data.get("board")):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", generated=True)
        status = data.get("status", "playing")
        if status != "playing":
            return Turn("这一局已经结束了，想继续可以点“再来一局”。", "relaxed", generated=True)
        pvp = self._is_pvp(data)
        side_name = data.get("next")
        if side_name not in SIDES:
            return Turn("当前轮到哪一方还不明确，稍后再试。", generated=True)
        side = RED if side_name == "human" else BLACK
        if not pvp and side_name != "human":
            return Turn("等我把这一手走好，再给你提示。", generated=True)
        board = data["board"]
        chain = _active_chain(data, side)
        steps = _legal_steps(board, side, chain)
        if not steps:
            if pvp:
                return Turn(f"{self._seat_names(data)[side - 1]}现在没有可以走的着法了。",
                            "relaxed", generated=True)
            return Turn("现在没有可以走的着法了。", "relaxed", generated=True)
        picked = _choose_first_step(
            board, side, chain["at"] if chain else None, None,
            min(HINT_DEPTH, self.SEARCH_DEPTH), min(HINT_NODE_LIMIT, self.NODE_LIMIT),
            min(HINT_TIME_LIMIT, self.TIME_LIMIT))
        step = None
        if picked is not None:
            step = self._find_step(steps, picked[0], picked[1])
        if step is None:
            captures = [item for item in steps if item["capture"]]
            step = captures[0] if captures else steps[0]
        return Turn(self._hint_sentence(data, side, step, chain), generated=True)

    # ------------------------------------------------------------------ concede
    def concede(self, data):
        """Solo/party: the user resigns (counts as a loss).  PvP: side to move resigns."""
        if not isinstance(data, dict) or not _board_ok(data.get("board")):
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
        board = data["board"]
        red_left = _side_piece_count(board, RED)
        black_left = _side_piece_count(board, BLACK)
        moves = _int_or(data.get("move_count"), 0)
        if pvp:
            names = self._seat_names(data)
            side_name = data.get("next") if data.get("next") in SIDES else "human"
            loser_side = RED if side_name == "human" else BLACK
            outcome = "bot_won" if loser_side == RED else "user_won"
            winner_side = BLACK if loser_side == RED else RED
            self._set_terminal(data, outcome, "resigned")
            loser = names[loser_side - 1]
            winner = names[winner_side - 1]
            tail = (f"已经走了 {moves} 步，红方剩 {red_left} 子、黑方剩 {black_left} 子。"
                    if moves else f"棋盘刚摆好，红方 {red_left} 子、黑方 {black_left} 子都还在。")
            return Turn(
                f"{loser}认输了，这局由{winner}（{'红方' if winner_side == RED else '黑方'}）拿下。"
                + tail + "点“再来一局”可以重新开始。",
                "relaxed", True, outcome, generated=True,
            )
        self._set_terminal(data, "bot_won", "resigned")
        tail = (f"已经走了 {moves} 步，红方还剩 {red_left} 子、黑方 {black_left} 子。"
                if moves else "棋盘上才刚摆好，还没动子呢。")
        return Turn(
            "好，这一局算你认输，我收下这一胜。" + tail + "想再玩时点“再来一局”，我们重新摆一盘。",
            "relaxed", True, "bot_won", generated=True,
        )

    def abandon(self, data):
        """Shell 放弃本局 / idle expiry: stop the view without a win or loss.

        ``concede`` stays the explicit 认输 path (counted as a loss).  The
        shared stop flow calls this hook instead, so the finished board never
        shows “伙伴获胜 / 你输了” for a round that was abandoned and left the
        records untouched.
        """
        if not isinstance(data, dict) or not _board_ok(data.get("board")):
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
        side = RED if side_name == "human" else BLACK
        actor = self._seat_names(source)[side - 1] if pvp else ("你" if side == RED else "我")
        parsed = self.parse_action(text)
        if parsed is None:
            return f"{actor}想走一步（这一步的输入没能看懂）"
        (frm_row, frm_col), (to_row, to_col) = parsed
        board = source.get("board")
        color = "红方" if side == RED else "黑方"
        if not _board_ok(board):
            return f"{actor}想把棋子从{_cell_label(frm_row, frm_col)}走到{_cell_label(to_row, to_col)}"
        piece = board[frm_row][frm_col]
        if _piece_side(piece) != side:
            return f"{actor}想动{_cell_label(frm_row, frm_col)}的棋子（那不是{color}的棋子）"
        base = f"{actor}把自己的{_piece_title(piece)}从{_cell_label(frm_row, frm_col)}"
        dr, dc = to_row - frm_row, to_col - frm_col
        if abs(dr) == 2 and abs(dc) == 2:
            over_row, over_col = (frm_row + to_row) // 2, (frm_col + to_col) // 2
            middle = board[over_row][over_col]
            base += f"跳到{_cell_label(to_row, to_col)}"
            if _piece_side(middle) not in (0, side):
                base += f"，想吃掉{_piece_title(middle)}（{_cell_label(over_row, over_col)}）"
        else:
            base += f"走到{_cell_label(to_row, to_col)}"
        if not _is_king(piece) and to_row == _promo_row(side):
            base += "，到达底线升王"
        return base

    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe fields; every value is a fresh copy."""
        source = data if isinstance(data, dict) else {}
        board = _safe_board(source.get("board"))
        pvp = bool(source.get("pvp"))
        raw_status = source.get("status")
        status = raw_status if raw_status in STATUSES else "playing"
        finished = status in TERMINAL
        outcome = status if finished else ""
        if finished:
            next_turn = "finished"
            side = 0
        else:
            next_turn = source.get("next") if source.get("next") in SIDES else "human"
            side = RED if next_turn == "human" else BLACK
        chain = _active_chain({"board": board, "chain": source.get("chain")}, side) if not finished else None
        legal = _legal_steps(board, side, chain) if not finished else []

        recent = []
        raw_recent = source.get("recent_moves")
        if isinstance(raw_recent, list):
            for item in raw_recent[-RECENT_LIMIT:]:
                move = _sanitize_move(item)
                if move is not None:
                    recent.append(move)
        last_move = _sanitize_move(source.get("last_move"))
        if last_move is None and recent:
            last_move = dict(recent[-1])

        move_count = _int_or(source.get("move_count"), 0)
        capture_count = _int_or(source.get("capture_count"), 0)
        no_progress = _clamp_int(source.get("no_progress"), 0, DRAW_HALF_MOVES, 0)
        end_reason = source.get("end_reason")
        if (not isinstance(end_reason, str) or end_reason not in END_REASONS
                or status not in RESULT_STATUSES):
            end_reason = ""

        view = {
            "game_name": self.name,
            "board": board,
            "next": next_turn,
            "status": status,
            "outcome": outcome,
            "finished": finished,
            "end_reason": end_reason,
            "legal_moves": legal,
            "chain": chain,
            "last_move": last_move,
            "recent_moves": recent,
            "move_count": move_count,
            "capture_count": capture_count,
            "no_progress": no_progress,
            "pieces": _pieces_summary(board),
            "sides": ["红方", "黑方"],
            "rules": self.instructions(source) if _board_ok(source.get("board")) or pvp else _BROKEN_VIEW_RULES,
            "coordinates": _COORDINATES,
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
        if status == "playing":
            next_turn = view.get("next") if view.get("next") in SIDES else "human"
        else:
            next_turn = "finished"
        move_count = _int_or(view.get("move_count"), 0)

        board = _safe_board(view.get("board"))
        pieces = _pieces_summary(board)
        raw_pieces = view.get("pieces")
        if isinstance(raw_pieces, dict):
            for side_key in ("red", "black"):
                raw_side = raw_pieces.get(side_key)
                if isinstance(raw_side, dict):
                    for field in ("men", "kings", "total"):
                        if type(raw_side.get(field)) is int and raw_side.get(field) >= 0:
                            pieces[side_key][field] = raw_side[field]

        recent = []
        raw_recent = view.get("recent_moves")
        if isinstance(raw_recent, list):
            for item in raw_recent[-6:]:
                move = _sanitize_move(item)
                if move is None:
                    continue
                side_label = "红方" if move["seat"] == 0 else "黑方"
                recent.append({
                    "seat": move["seat"],
                    "side": side_label,
                    "from": _cell_label(*move["from"]),
                    "to": _cell_label(*move["to"]),
                    "captured": len(move["captured"]),
                    "promoted": move["promoted"],
                    "chain": move["chain"],
                    "label": (f"{side_label} {_cell_label(*move['from'])} → {_cell_label(*move['to'])}"
                              + (f"，吃 {len(move['captured'])} 子" if move["captured"] else "")
                              + ("，连跳" if move["chain"] else "")
                              + ("，升王" if move["promoted"] else "")),
                })

        last = None
        raw_last = view.get("last_move")
        if isinstance(raw_last, dict):
            move = _sanitize_move(raw_last)
            if move is not None:
                side_label = "红方" if move["seat"] == 0 else "黑方"
                last = {
                    "seat": move["seat"],
                    "side": side_label,
                    "from": _cell_label(*move["from"]),
                    "to": _cell_label(*move["to"]),
                    "captured": len(move["captured"]),
                    "promoted": move["promoted"],
                    "chain": move["chain"],
                    "label": (f"{side_label} {_cell_label(*move['from'])} → {_cell_label(*move['to'])}"
                              + (f"，吃 {len(move['captured'])} 子" if move["captured"] else "")
                              + ("，连跳" if move["chain"] else "")
                              + ("，升王" if move["promoted"] else "")),
                }
        if last is None and recent:
            last = dict(recent[-1])

        red = pieces["red"]
        black = pieces["black"]
        count_text = (f"红方剩 {red['total']} 子（{red['kings']} 王）、"
                      f"黑方剩 {black['total']} 子（{black['kings']} 王）")
        if pvp:
            red_name, black_name = names
            if status == "user_won":
                summary = f"西洋跳棋：共 {move_count} 步，{red_name}（红方）赢下这局；{count_text}。"
            elif status == "bot_won":
                summary = f"西洋跳棋：共 {move_count} 步，{black_name}（黑方）赢下这局；{count_text}。"
            elif status == "draw":
                summary = f"西洋跳棋：共 {move_count} 步，双方和棋；{count_text}。"
            elif status == "stopped":
                summary = f"西洋跳棋：共 {move_count} 步，这局已收起，未分胜负；{count_text}。"
            else:
                turn_name = red_name if next_turn == "human" else black_name
                turn_color = "红方" if next_turn == "human" else "黑方"
                summary = (f"西洋跳棋：共 {move_count} 步，轮到{turn_name}（{turn_color}）走子；"
                           f"{count_text}。")
        elif status == "user_won":
            summary = f"西洋跳棋：共 {move_count} 步，用户（红方）赢下这局；{count_text}。"
        elif status == "bot_won":
            summary = f"西洋跳棋：共 {move_count} 步，AI伙伴（黑方）赢下这局；{count_text}。"
        elif status == "draw":
            summary = f"西洋跳棋：共 {move_count} 步，双方和棋；{count_text}。"
        elif status == "stopped":
            summary = f"西洋跳棋：共 {move_count} 步，用户结束了这局，未分胜负；{count_text}。"
        else:
            turn_name = "用户" if next_turn == "human" else "AI伙伴"
            turn_color = "红方" if next_turn == "human" else "黑方"
            summary = (f"西洋跳棋：共 {move_count} 步，轮到{turn_name}（{turn_color}）走子；"
                       f"{count_text}。")
        reason = view.get("end_reason")
        reason_text = {
            "captured_all": "对方棋子已被吃光。",
            "no_moves": "对方已无合法着法。",
            "forty_moves": "连续 40 个半回合无吃子、无升王，按和棋处理。",
            "resigned": "一方认输。",
        }.get(reason if isinstance(reason, str) else "", "")
        if reason_text and status in RESULT_STATUSES:
            summary += reason_text
        no_progress = _clamp_int(view.get("no_progress"), 0, DRAW_HALF_MOVES, 0)
        if status == "playing":
            summary += f"当前已连续 {no_progress} 个半回合没有吃子或升王。"

        details = {
            "summary": summary,
            "move_count": move_count,
            "next": next_turn,
            "status": status,
            "outcome": status if status in TERMINAL else "",
            "pieces": pieces,
            "recent_moves": recent,
        }
        if last is not None:
            details["last_move"] = last
            details["summary"] += f"最近一手：{last['label']}。"
        if pvp:
            details["pvp"] = True
            details["seat_names"] = list(names)
        return details
