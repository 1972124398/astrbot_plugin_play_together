"""Reversi / Othello rules and a local alpha-beta opponent.

The browser submits only ``{"row": r, "col": c}`` (0-based, top-left origin)
or one of a couple of documented aliases.  Legality, flipping in all eight
directions, automatic passes and final disc counting all live here, so the
companion never asks a language model for a move.  ``public`` is an explicit
allowlist: bitboards, search scores, node counts and transposition details
never leave this module.
"""

import asyncio
import json
import time

from .game_api import BOARD_GAMES, Game, Turn

SIZE = 8
BLACK = 1
WHITE = 2
HUMAN = BLACK
AI = WHITE
DIRECTIONS = tuple((dr, dc) for dr in (-1, 0, 1) for dc in (-1, 0, 1) if dr or dc)
CORNER_CELLS = frozenset({(0, 0), (0, SIZE - 1), (SIZE - 1, 0), (SIZE - 1, SIZE - 1)})

# Classic corner / X-square / C-square weights.  Corners are worth far more
# than anything else, X-squares (diagonally next to a corner) are poison and
# C-squares (orthogonally next to a corner) are risky while the corner is open.
POSITION_WEIGHTS = (
    (120, -28, 14, 6, 6, 14, -28, 120),
    (-28, -60, -6, -4, -4, -6, -60, -28),
    (14, -6, 8, 2, 2, 8, -6, 14),
    (6, -4, 2, 0, 0, 2, -4, 6),
    (6, -4, 2, 0, 0, 2, -4, 6),
    (14, -6, 8, 2, 2, 8, -6, 14),
    (-28, -60, -6, -4, -4, -6, -60, -28),
    (120, -28, 14, 6, 6, 14, -28, 120),
)
_WEIGHT_BY_BIT = tuple(weight for row in POSITION_WEIGHTS for weight in row)

_FULL = (1 << (SIZE * SIZE)) - 1
WIN_SCORE = 100_000
TERMINAL_SCALE = 2_000


def _build_steps():
    """Precompute (shift, source-mask, shift-left?) for all eight directions.

    A step only keeps source bits that still have a neighbour in that
    direction, so a shift can never wrap from one edge onto the next row.
    """
    steps = []
    for dr, dc in DIRECTIONS:
        shift = dr * SIZE + dc
        source = 0
        for row in range(SIZE):
            for col in range(SIZE):
                if 0 <= row + dr < SIZE and 0 <= col + dc < SIZE:
                    source |= 1 << (row * SIZE + col)
        steps.append((shift, source, shift > 0))
    return tuple(steps)


_STEPS = _build_steps()


class _SearchAbort(Exception):
    """Raised internally when the node, depth or time budget is exhausted."""


class ReversiGame(Game):
    companion_speech = True
    player_roles = {"human": "用户玩家执黑子，先手", "ai": "你，AI伙伴执白子，后手"}
    name = "黑白棋"
    short_name = "黑白棋"
    aliases = {"reversi", "othello", "黑白棋", "翻转棋", "奥赛罗", "翻转黑白棋", "黑白棋对弈"}
    description = "你执黑子先手，我执白子后手。在 8×8 棋盘上夹住对方棋子翻转，角位与行动力都要算一算。"
    icon = "◐"
    category = BOARD_GAMES
    duration = "5–15 分钟"
    web_script = "games/reversi.js"
    quick_messages = (
        ("这步怎么样？", "你觉得我刚才这一步怎么样？"),
        ("有什么打算？", "你刚才那步有什么打算？我想听听思路，先别替我落子。"),
        ("别放水哦", "认真一点，别故意让我，我想好好和你下一局。"),
    )

    # Local search settings.  Iterative deepening stops at SEARCH_DEPTH, when
    # the node budget is spent, or when the soft time limit expires.  Typical
    # replies take a few dozen milliseconds in the opening and well under a
    # second in busy midgame positions.
    SEARCH_DEPTH = 5
    NODE_LIMIT = 5000
    TIME_LIMIT = 0.80
    AI_DELAY = 0.4

    # -------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        board = [[0] * SIZE for _ in range(SIZE)]
        # Standard Othello opening, row 0 at the top, column 0 on the left:
        # d4/e5 white and e4/d5 black in the central 2x2 crossing.
        board[3][3], board[3][4] = WHITE, BLACK   # d4, e4
        board[4][3], board[4][4] = BLACK, WHITE   # d5, e5
        return {
            "board": board,
            "next": "human",
            "moves": [],
            "status": "playing",
            "last_pass": None,
        }

    def restart(self, config, rng, previous_view):
        data = self.start(config, rng)
        # A PvP rematch may hand back the previous public view.  Keep the two
        # seat identities and the PvP marker so the caller can rely on either
        # ``restart`` or ``start`` + injection without dropping them.
        if isinstance(previous_view, dict) and previous_view.get("pvp"):
            data["pvp"] = True
            names = previous_view.get("seat_names")
            if isinstance(names, (list, tuple)) and len(names) == 2:
                data["seat_names"] = list(names)
        return data

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    def opening(self, data):
        if data.get("pvp"):
            black, white = self._pvp_names(data)
            return Turn(
                f"双人黑白棋开始：{black} 执黑子先手，{white} 执白子后手。"
                "8×8 棋盘中央已经摆好两黑两白四枚棋子；每次落子都要横、竖或斜线夹住并翻转至少一枚对方棋子，"
                "没有合法落点就自动跳过。等双方都无子可下时盘面棋子多的一方获胜，一样多就是和棋。"
            )
        return Turn(
            "来下黑白棋吧！你执黑子先手，我执白子后手。8×8 棋盘中央已经摆好两黑两白四枚棋子；"
            "每次落子都要横、竖或斜线夹住并翻转至少一枚对方棋子，没有合法落点就自动跳过。"
            "等双方都无子可下时盘面棋子多的一方获胜，一样多就是和棋。"
        )

    def instructions(self, data):
        if data.get("pvp"):
            black, white = self._pvp_names(data)
            return (f"8×8 黑白棋（翻转棋）双人对战：{black} 执黑子先手，{white} 执白子后手。"
                    "轮到自己时把棋子落在空位上，横、竖或斜线夹住至少一枚对方棋子，被夹住的棋子就翻成己方颜色；"
                    "没有合法落点会自动跳过，不要求额外操作。双方都无子可下时按盘面棋子数判胜负，"
                    "一样多则为和棋。角位最稳，落子前别忘了看看会不会把角让给对手。")
        return ("8×8 黑白棋（翻转棋）：你执黑子先手，伙伴执白子后手。先把棋子落在空位上，"
                "横、竖或斜线夹住至少一枚白子，被夹住的白子就翻成黑子；轮到你时如果没有合法落点，"
                "系统会自动帮你跳过，不要求额外操作。双方都无子可下时按盘面棋子数判胜负，"
                "一样多则为和棋。角位最稳，落子前别忘了看看会不会把角让给对手。")

    # ---------------------------------------------------------------- parsing
    @staticmethod
    def parse_move(text):
        """Return ``(row, col)`` from a strict but tolerant coordinate payload.

        Accepted object shapes (extra keys are rejected):
        ``{"row": r, "col": c}``, ``{"r": r, "c": c}``,
        ``{"move": [r, c]}`` and ``{"move": {"row": r, "col": c}}``.
        Booleans, floats, numeric strings and out-of-range values are refused.
        """
        if isinstance(text, dict):
            action = text
        elif isinstance(text, str):
            raw = text.strip()
            if not raw:
                return None
            try:
                action = json.loads(raw)
            except (TypeError, ValueError):
                return None
        else:
            return None
        if not isinstance(action, dict):
            return None
        keys = frozenset(action)
        pair = None
        if keys == {"row", "col"}:
            pair = (action["row"], action["col"])
        elif keys == {"r", "c"}:
            pair = (action["r"], action["c"])
        elif keys == {"move"}:
            move = action["move"]
            if isinstance(move, dict):
                if frozenset(move) == {"row", "col"}:
                    pair = (move["row"], move["col"])
                elif frozenset(move) == {"r", "c"}:
                    pair = (move["r"], move["c"])
            elif isinstance(move, (list, tuple)) and len(move) == 2:
                pair = (move[0], move[1])
        if pair is None or type(pair[0]) is not int or type(pair[1]) is not int:
            return None
        row, col = pair
        if not (0 <= row < SIZE and 0 <= col < SIZE):
            return None
        return row, col

    # ------------------------------------------------------------------- rules
    @staticmethod
    def flips_for(board, row, col, player):
        """Cells flipped by ``player`` placing at an empty (row, col), in ray order."""
        if player not in (BLACK, WHITE):
            return []
        if not (0 <= row < SIZE and 0 <= col < SIZE) or board[row][col]:
            return []
        opponent = WHITE if player == BLACK else BLACK
        flipped = []
        for dr, dc in DIRECTIONS:
            ray = []
            r, c = row + dr, col + dc
            while 0 <= r < SIZE and 0 <= c < SIZE and board[r][c] == opponent:
                ray.append((r, c))
                r, c = r + dr, c + dc
            if ray and 0 <= r < SIZE and 0 <= c < SIZE and board[r][c] == player:
                flipped.extend(ray)
        return flipped

    def legal_moves(self, board, player=HUMAN):
        """Every legal placement for ``player``, row-major order."""
        moves = []
        if not isinstance(board, list) or len(board) != SIZE:
            return moves
        for row in range(SIZE):
            line = board[row]
            if not isinstance(line, list) or len(line) != SIZE:
                return []
            for col in range(SIZE):
                if line[col] == 0 and self.flips_for(board, row, col, player):
                    moves.append((row, col))
        return moves

    @staticmethod
    def disc_counts(board):
        black = white = 0
        for line in board:
            for value in line:
                if value == BLACK:
                    black += 1
                elif value == WHITE:
                    white += 1
        return {"black": black, "white": white}

    def _legal_map(self, board):
        """Map every legal human placement to the exact flips it would make."""
        result = {}
        for row in range(SIZE):
            for col in range(SIZE):
                if board[row][col] == 0:
                    flipped = self.flips_for(board, row, col, HUMAN)
                    if flipped:
                        result[(row, col)] = flipped
        return result

    def _place(self, data, row, col, player, flipped):
        """Mutate the private board and move log for one validated move."""
        board = data["board"]
        for flip_row, flip_col in flipped:
            board[flip_row][flip_col] = player
        board[row][col] = player
        data["moves"].append({
            "player": player,
            "row": row,
            "col": col,
            "flipped": [{"row": r, "col": c} for r, c in flipped],
        })

    def _finish(self, data, moved_player):
        """Score the final board; ``moved_player`` made the last accepted move."""
        counts = self.disc_counts(data["board"])
        black, white = counts["black"], counts["white"]
        if black > white:
            status = "user_won"
        elif white > black:
            status = "bot_won"
        else:
            status = "draw"
        data["status"] = status
        data["next"] = "ai" if moved_player == HUMAN else "human"
        data["last_pass"] = None
        return status, black, white

    def _result_turn(self, data, moved_player, prefix):
        status, black, white = self._finish(data, moved_player)
        if status == "user_won":
            facts = (f"{prefix}双方都没有合法落点了。终局盘点：黑子 {black} 枚、白子 {white} 枚，"
                     f"你以 {black} 比 {white} 赢下这局，漂亮！点“再来一局”我们再来一盘。")
            return Turn(facts, "impressed", True, "user_won", generated=True)
        if status == "bot_won":
            facts = (f"{prefix}双方都没有合法落点了。终局盘点：白子 {white} 枚、黑子 {black} 枚，"
                     f"我以 {white} 比 {black} 拿下这局。点“再来一局”再战一盘？")
            return Turn(facts, "smug", True, "bot_won", generated=True)
        facts = (f"{prefix}双方都没有合法落点了。终局盘点：黑子 {black} 枚、白子 {white} 枚，"
                 "旗鼓相当，这局和棋。点“再来一局”重新来过。")
        return Turn(facts, "relaxed", True, "draw", generated=True)

    @staticmethod
    def _corner_note(row, col, player):
        if (row, col) not in CORNER_CELLS:
            return ""
        return "占住角位，根基稳了。" if player == HUMAN else "我先占住一个角位。"

    def advance(self, data, text, rng):
        """Apply one turn (solo human; in PvP whichever seat is to move).

        Illegal payloads never change the state.
        """
        if data.get("pvp"):
            return self._advance_pvp(data, text, rng)
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        if data.get("next") != "human":
            return Turn("先等我把这一手落好，就轮到你了。", generated=True)
        move = self.parse_move(text)
        if move is None:
            return Turn("落点没看懂。点棋盘上发光的空位就能落子，"
                        '也可以按行、列传 {"row": 3, "col": 2}。', generated=True)
        row, col = move
        board = data["board"]
        if board[row][col] != 0:
            return Turn(f"第 {row + 1} 行第 {col + 1} 列已经有棋子了，换一个空位试试。", generated=True)
        flipped = self.flips_for(board, row, col, HUMAN)
        if not flipped:
            return Turn(f"第 {row + 1} 行第 {col + 1} 列不能落子：必须沿着横、竖或斜线"
                        "夹住至少一枚白子才能落子翻转。", generated=True)
        self._place(data, row, col, HUMAN, flipped)
        prefix = (f"你在第 {row + 1} 行第 {col + 1} 列落子，翻转了 {len(flipped)} 枚白子。"
                  + self._corner_note(row, col, HUMAN))
        human_moves = self.legal_moves(board, HUMAN)
        ai_moves = self.legal_moves(board, AI)
        if not human_moves and not ai_moves:
            return self._result_turn(data, HUMAN, prefix)
        if not ai_moves:
            # The companion has nowhere to play: skip its turn right here so
            # the browser never has to send a synthetic pass.
            data["next"] = "human"
            data["last_pass"] = "ai"
            return Turn(prefix + "我这边没有合法落点了，跳过这一手，轮到你继续下。", generated=True)
        data["next"] = "ai"
        data["last_pass"] = None
        return Turn(prefix + "轮到我想一想。", generated=True)

    # ---------------------------------------------------------------------- PvP
    @staticmethod
    def _pvp_names(data):
        """Seat names injected by the multi-player core, with safe fallbacks.

        Seat 0 (``human``/black) moves first; seat 1 (``ai``/white) moves second.
        Names are only used in neutral, shared transcript text.
        """
        raw = data.get("seat_names") if isinstance(data, dict) else None
        names = []
        for index, fallback in enumerate(("玩家 1", "玩家 2")):
            name = raw[index] if isinstance(raw, (list, tuple)) and len(raw) > index else None
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
            else:
                names.append(fallback)
        return names[0], names[1]

    def _pvp_result_turn(self, data, moved_player, prefix):
        """Score the final board in PvP and describe it without any "you/AI"."""
        status, black, white = self._finish(data, moved_player)
        black_name, white_name = self._pvp_names(data)
        if status == "user_won":
            facts = (f"{prefix}双方都没有合法落点了。终局盘点：黑子 {black} 枚、白子 {white} 枚，"
                     f"{black_name} 以 {black} 比 {white} 赢下这局。")
            return Turn(facts, "impressed", True, "user_won", generated=True)
        if status == "bot_won":
            facts = (f"{prefix}双方都没有合法落点了。终局盘点：白子 {white} 枚、黑子 {black} 枚，"
                     f"{white_name} 以 {white} 比 {black} 赢下这局。")
            return Turn(facts, "smug", True, "bot_won", generated=True)
        facts = (f"{prefix}双方都没有合法落点了。终局盘点：黑子 {black} 枚、白子 {white} 枚，"
                 "旗鼓相当，这局和棋。")
        return Turn(facts, "relaxed", True, "draw", generated=True)

    def _pvp_skip_turn(self, data, mover):
        """Auto-pass for ``mover`` when that side has no legal placement.

        Used only when the side to move is already stuck (normally the pass is
        applied right after the opponent's accepted move, so the browser never
        has to send a synthetic pass).  Never appends a move; finishes the game
        when neither side can play.
        """
        board = data["board"]
        side = "human" if mover == HUMAN else "ai"
        other_side = "ai" if mover == HUMAN else "human"
        other_player = WHITE if mover == HUMAN else BLACK
        black_name, white_name = self._pvp_names(data)
        mover_name = black_name if mover == BLACK else white_name
        other_name = white_name if mover == BLACK else black_name
        if not self.legal_moves(board, other_player):
            return self._pvp_result_turn(data, mover, f"{mover_name}没有合法落点，{other_name}也没有合法落点了。")
        data["next"] = other_side
        data["last_pass"] = side
        return Turn(f"{mover_name}没有合法落点，自动跳过这一手，轮到{other_name}落子。", generated=True)

    def _advance_pvp(self, data, text, rng):
        """Apply one accepted turn for whichever side ``data["next"]`` names.

        ``human`` is seat 0 (black, first) and ``ai`` is seat 1 (white, second);
        there is no local AI opponent in PvP.  Any invalid payload leaves the
        state untouched.  After an accepted placement the opponent is passed
        automatically when they have no legal move (and the mover keeps the
        turn), or the game ends by disc count when neither side can move.
        """
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        side = data.get("next")
        if side not in ("human", "ai"):
            return Turn("当前轮到哪一方还不明确，请刷新后再试。", generated=True)
        mover = HUMAN if side == "human" else AI
        other_side = "ai" if side == "human" else "human"
        other = WHITE if mover == HUMAN else BLACK
        black_name, white_name = self._pvp_names(data)
        mover_name = black_name if mover == BLACK else white_name
        other_name = white_name if mover == BLACK else black_name
        board = data["board"]

        move = self.parse_move(text)
        if move is None:
            return Turn("落点没看懂。点棋盘上发光的空位就能落子，"
                        '也可以按行、列传 {"row": 3, "col": 2}。', generated=True)
        row, col = move
        if not self.legal_moves(board, mover):
            # Defensive: a consistent PvP state auto-passes immediately after
            # every move, so this only fires for hand-built/legacy positions.
            return self._pvp_skip_turn(data, mover)
        if board[row][col] != 0:
            return Turn(f"第 {row + 1} 行第 {col + 1} 列已经有棋子了，换一个空位试试。", generated=True)
        flipped = self.flips_for(board, row, col, mover)
        if not flipped:
            opponent_piece = "白" if mover == BLACK else "黑"
            return Turn(f"第 {row + 1} 行第 {col + 1} 列不能落子：必须沿着横、竖或斜线"
                        f"夹住至少一枚{opponent_piece}子才能落子翻转。", generated=True)

        self._place(data, row, col, mover, flipped)
        prefix = (f"{mover_name}在第 {row + 1} 行第 {col + 1} 列落子，翻转了 {len(flipped)} 枚"
                  f"{'白' if mover == BLACK else '黑'}子。")
        if (row, col) in CORNER_CELLS:
            prefix += f"{mover_name}占住角位。"

        other_moves = self.legal_moves(board, other)
        own_moves = self.legal_moves(board, mover)
        if not other_moves and not own_moves:
            return self._pvp_result_turn(data, mover, prefix)
        if not other_moves:
            # The opponent has nowhere to play: skip their turn right here so
            # the browser never has to send a synthetic pass.  The mover keeps
            # the turn (and keeps placing while the opponent stays stuck).
            data["next"] = side
            data["last_pass"] = other_side
            return Turn(prefix + f"{other_name}没有合法落点，自动跳过这一手，轮到{mover_name}继续落子。",
                        generated=True)
        data["next"] = other_side
        data["last_pass"] = None
        return Turn(prefix + f"轮到{other_name}落子。", generated=True)

    # ---------------------------------------------------------------------- AI
    @staticmethod
    def _flips_bits(own, opp, bit):
        """Bitboard version of :meth:`flips_for` for the stone ``bit``."""
        flipped = 0
        for shift, source, left in _STEPS:
            if left:
                x = (bit & source) << shift
                run = 0
                while x & opp:
                    run |= x
                    x = (x & source) << shift
            else:
                x = (bit & source) >> -shift
                run = 0
                while x & opp:
                    run |= x
                    x = (x & source) >> -shift
            if run and (x & own):
                flipped |= run
        return flipped

    @classmethod
    def _move_bits(cls, own, opp):
        """Every legal move bit for the side owning ``own``."""
        return cls._bits_from_mask(cls._legal_mask(own, opp))

    @staticmethod
    def _bits_from_mask(mask):
        moves = []
        while mask:
            bit = mask & -mask
            mask -= bit
            moves.append(bit)
        return moves

    @classmethod
    def _legal_mask(cls, own, opp):
        """Bit mask of legal placements, found by ray-propagation per direction.

        For each direction every own stone seeds a frontier of adjacent
        opponent stones; the empty square just past any run is a legal move.
        """
        empty = _FULL & ~(own | opp)
        moves = 0
        for shift, source, left in _STEPS:
            if left:
                frontier = ((own & source) << shift) & opp
                while frontier:
                    nxt = (frontier & source) << shift
                    moves |= nxt & empty
                    frontier = nxt & opp
            else:
                frontier = ((own & source) >> -shift) & opp
                while frontier:
                    nxt = (frontier & source) >> -shift
                    moves |= nxt & empty
                    frontier = nxt & opp
        return moves

    @staticmethod
    def _frontier(empty):
        """All cells touching at least one empty cell (eight directions)."""
        reached = 0
        for shift, source, left in _STEPS:
            reached |= ((empty & source) << shift) if left else ((empty & source) >> -shift)
        return reached & _FULL

    @staticmethod
    def _bitboards(board, player):
        own = opp = 0
        for row in range(SIZE):
            line = board[row]
            for col in range(SIZE):
                value = line[col]
                if value == player:
                    own |= 1 << (row * SIZE + col)
                elif value in (BLACK, WHITE):
                    opp |= 1 << (row * SIZE + col)
        return own, opp

    @classmethod
    def _evaluate(cls, own, opp):
        """Heuristic score from the side owning ``own``'s point of view.

        Positional weights (corners good, X/C squares bad) dominate, with
        mobility, frontier discs and a late-game disc count completing it.
        """
        score = 0
        bits = own
        while bits:
            bit = bits & -bits
            score += _WEIGHT_BY_BIT[bit.bit_length() - 1]
            bits -= bit
        bits = opp
        while bits:
            bit = bits & -bits
            score -= _WEIGHT_BY_BIT[bit.bit_length() - 1]
            bits -= bit

        my_moves = cls._move_bits(own, opp)
        their_moves = cls._move_bits(opp, own)
        total = len(my_moves) + len(their_moves)
        if total:
            score += (len(my_moves) - len(their_moves)) * 120 // total

        empty = _FULL & ~(own | opp)
        if empty:
            adjacent = cls._frontier(empty)
            score += ((opp & adjacent).bit_count() - (own & adjacent).bit_count()) * 3
            empties = empty.bit_count()
            if empties <= 12:
                score += (own.bit_count() - opp.bit_count()) * (20 if empties <= 6 else 8)
        return score

    @staticmethod
    def _terminal(own, opp):
        return (own.bit_count() - opp.bit_count()) * TERMINAL_SCALE

    @classmethod
    def _preferred_move(cls, moves):
        """Corner-first deterministic fallback when a search was cut short."""
        return min(moves, key=lambda rc: (-POSITION_WEIGHTS[rc[0]][rc[1]], rc[0], rc[1]))

    def best_move(self, board, player=AI, max_depth=None, node_limit=None, time_limit=None):
        """Choose a legal move for ``player``.

        Returns ``(row, col, score, nodes)``.  ``(None, None, 0, 0)`` means the
        side has no legal placement.  Iterative-deepening negamax with
        alpha-beta runs under a hard node budget and a soft time budget, and
        the board is never modified.  The returned move is always legal.
        """
        if player not in (BLACK, WHITE) or not isinstance(board, list) or len(board) != SIZE:
            return None, None, 0, 0
        node_limit = self.NODE_LIMIT if node_limit is None else max(1, int(node_limit))
        max_depth = self.SEARCH_DEPTH if max_depth is None else max(0, int(max_depth))
        time_limit = self.TIME_LIMIT if time_limit is None else max(0.0, float(time_limit))
        try:
            own, opp = self._bitboards(board, player)
        except (TypeError, IndexError):
            return None, None, 0, 0
        flips = self._flips_bits
        move_bits = self._move_bits
        evaluate = self._evaluate
        terminal = self._terminal

        root_moves = move_bits(own, opp)
        if not root_moves:
            return None, None, 0, 0
        # Corners first at the root (and as the deterministic fallback).
        root_moves.sort(key=lambda bit: -_WEIGHT_BY_BIT[bit.bit_length() - 1])

        nodes = 0
        deadline = time.monotonic() + time_limit
        infinity = WIN_SCORE * 8

        def ordered(moves):
            moves.sort(key=lambda bit: -_WEIGHT_BY_BIT[bit.bit_length() - 1])
            return moves

        def negamax(me, other, depth, alpha, beta, passed):
            nonlocal nodes
            if nodes >= node_limit:
                raise _SearchAbort
            if (nodes & 7) == 0 and time.monotonic() > deadline:
                raise _SearchAbort
            nodes += 1
            moves = move_bits(me, other)
            if not moves:
                if passed:
                    return terminal(me, other)
                return -negamax(other, me, depth, -beta, -alpha, True)
            if depth <= 0:
                return evaluate(me, other)
            best = -infinity
            for bit in ordered(moves):
                flipped = flips(me, other, bit)
                value = -negamax(other & ~flipped, me | bit | flipped, depth - 1,
                                 -beta, -alpha, False)
                if value > best:
                    best = value
                    if value > alpha:
                        alpha = value
                        if alpha >= beta:
                            break
            return best

        best_bit = root_moves[0]
        best_score = 0
        for depth in range(1, max_depth + 1):
            try:
                alpha, beta = -infinity, infinity
                local_best, local_score = None, -infinity
                for bit in root_moves:
                    flipped = flips(own, opp, bit)
                    value = -negamax(opp & ~flipped, own | bit | flipped, depth - 1,
                                     -beta, -alpha, False)
                    if value > local_score:
                        local_score, local_best = value, bit
                    if value > alpha:
                        alpha = value
                best_bit, best_score = local_best, local_score
                if best_bit != root_moves[0]:
                    root_moves.remove(best_bit)
                    root_moves.insert(0, best_bit)
                if abs(best_score) >= WIN_SCORE:
                    break
            except _SearchAbort:
                break

        index = best_bit.bit_length() - 1
        return index // SIZE, index % SIZE, int(best_score), nodes

    def ai_delay(self, data):
        if data.get("pvp"):
            return None
        if data.get("status", "playing") != "playing":
            return None
        return self.AI_DELAY if data.get("next") == "ai" else None

    async def ai_turn(self, data, rng, speak):
        """Play one local white move, passing when white has no legal move."""
        if data.get("pvp"):
            # Two humans share the room; the scheduler never enqueues AI here.
            # Keep the call harmless (and read-only) if an old caller tries.
            return Turn("双人对战由两位玩家轮流落子，不需要 AI 代走。", "relaxed", generated=True)
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        if data.get("next") != "ai":
            return Turn("轮到你了，点一个发光的空位落子吧。", generated=True)
        board = data["board"]
        ai_moves = self.legal_moves(board, AI)
        if not ai_moves:
            if not self.legal_moves(board, HUMAN):
                return self._result_turn(data, AI, "我这边没有合法落点，你这边也没有了。")
            data["next"] = "human"
            data["last_pass"] = "ai"
            return Turn("我这边没有合法落点了，跳过这一手，轮到你落子。", generated=True)

        row, col, _score, _nodes = await asyncio.to_thread(self.best_move, board, AI)
        if (row, col) not in ai_moves:  # Local search, but never trust it blindly.
            row, col = self._preferred_move(ai_moves)
        flipped = self.flips_for(board, row, col, AI)
        self._place(data, row, col, AI, flipped)
        prefix = (f"我在第 {row + 1} 行第 {col + 1} 列落子，翻转了 {len(flipped)} 枚黑子。"
                  + self._corner_note(row, col, AI))

        human_moves = self.legal_moves(board, HUMAN)
        ai_next = self.legal_moves(board, AI)
        if not human_moves and not ai_next:
            return self._result_turn(data, AI, prefix)
        if not human_moves:
            # The human has no move: skip that turn automatically and let the
            # scheduler call ai_turn again after ai_delay (next stays "ai").
            data["next"] = "ai"
            data["last_pass"] = "human"
            return Turn(prefix + "你这边没有合法落点了，我先跳过你的回合，继续落子。", generated=True)
        data["next"] = "human"
        data["last_pass"] = None
        return Turn(prefix + "轮到你了。", generated=True)

    def hint(self, data):
        if data.get("pvp"):
            return self._pvp_hint(data)
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，想继续可以点“再来一局”。", "relaxed", generated=True)
        if data.get("next") != "human":
            return Turn("等我把这一手落好，再给你提示。", generated=True)
        board = data["board"]
        legal = self.legal_moves(board, HUMAN)
        if not legal:
            return Turn("现在没有可以落子的地方了，稍等看看盘面结果。", "relaxed", generated=True)
        row, col, _score, _nodes = self.best_move(
            board, HUMAN, max_depth=min(4, self.SEARCH_DEPTH), node_limit=min(self.NODE_LIMIT, 3000))
        if (row, col) not in legal:
            row, col = self._preferred_move(legal)
        flipped = self.flips_for(board, row, col, HUMAN)
        where = f"第 {row + 1} 行第 {col + 1} 列"
        if (row, col) in CORNER_CELLS:
            return Turn(f"可以看看{where}：角位最稳，落下去能翻转 {len(flipped)} 枚白子，"
                        "还能卡住对手的边角。", generated=True)
        return Turn(f"可以看看{where}，落下去能翻转 {len(flipped)} 枚白子；"
                    "落子前留意一下，别把角位让给对手。", generated=True)

    def _pvp_hint(self, data):
        """Suggest a legal placement for whichever seat is to move; read-only."""
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，想继续可以点“再来一局”。", "relaxed", generated=True)
        side = data.get("next") if data.get("next") in ("human", "ai") else "human"
        player = HUMAN if side == "human" else AI
        black_name, white_name = self._pvp_names(data)
        name = black_name if player == BLACK else white_name
        board = data["board"]
        legal = self.legal_moves(board, player)
        if not legal:
            return Turn(f"{name}现在没有可以落子的地方了，系统会自动跳过这一手。",
                        "relaxed", generated=True)
        row, col, _score, _nodes = self.best_move(
            board, player, max_depth=min(4, self.SEARCH_DEPTH), node_limit=min(self.NODE_LIMIT, 3000))
        if (row, col) not in legal:
            row, col = self._preferred_move(legal)
        flipped = self.flips_for(board, row, col, player)
        where = f"第 {row + 1} 行第 {col + 1} 列"
        opponent_piece = "白" if player == BLACK else "黑"
        if (row, col) in CORNER_CELLS:
            return Turn(f"提示：{name}可以看看{where}，角位最稳，落下去能翻转 {len(flipped)} 枚{opponent_piece}子，"
                        "还能卡住对手的边角。", generated=True)
        return Turn(f"提示：{name}可以看看{where}，落下去能翻转 {len(flipped)} 枚{opponent_piece}子；"
                    "落子前留意一下，别把角位让给对手。", generated=True)

    def concede(self, data):
        if data.get("pvp"):
            if data.get("status", "playing") != "playing":
                # A finished PvP game (won, lost, drawn or stopped) must keep
                # its result: conceding twice never rewrites the outcome.
                return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
            side = data.get("next") if data.get("next") in ("human", "ai") else "human"
            black_name, white_name = self._pvp_names(data)
            if side == "human":
                # Seat 0 (black) forfeits while it is their turn -> seat 1 wins.
                data["status"] = "bot_won"
                data["next"] = "ai"
                facts = f"{black_name} 认输了，这局由 {white_name} 拿下。"
                outcome = "bot_won"
            else:
                # Seat 1 (white) forfeits while it is their turn -> seat 0 wins.
                data["status"] = "user_won"
                data["next"] = "human"
                facts = f"{white_name} 认输了，这局由 {black_name} 拿下。"
                outcome = "user_won"
            data["last_pass"] = None
            return Turn(facts, "relaxed", True, outcome, generated=True)
        moves = len(data.get("moves", []))
        data["status"] = "stopped"
        data["next"] = "human"
        data["last_pass"] = None
        tail = (f"已经下了 {moves} 手。想再玩时点“再来一局”，我们重新摆一盘。"
                if moves else "棋盘还没落子。想玩时点“再来一局”就好。")
        return Turn("好，那这一局就先收在这里。" + tail, "relaxed", True, "stopped", generated=True)

    # ---------------------------------------------------------------- projection
    @staticmethod
    def _describe_move(move):
        player = move.get("player")
        row, col = move.get("row"), move.get("col")
        flipped = move.get("flipped", [])
        return {
            "player": player,
            "actor": "human" if player == HUMAN else "ai",
            "piece": "黑子" if player == HUMAN else "白子",
            "row": row,
            "col": col,
            "label": f"第 {row + 1} 行第 {col + 1} 列",
            "flipped": len(flipped) if isinstance(flipped, list) else 0,
        }

    def describe_action(self, data, text):
        move = self.parse_move(text)
        if move is None:
            return "在黑白棋棋盘上选了一步（落点无效）"
        pvp = bool(isinstance(data, dict) and data.get("pvp"))
        side = data.get("next") if isinstance(data, dict) and data.get("next") in ("human", "ai") else "human"
        mover = HUMAN if side == "human" else AI
        row, col = move
        where = f"第 {row + 1} 行第 {col + 1} 列"
        board = data.get("board") if isinstance(data, dict) else None
        valid_board = (isinstance(board, list) and len(board) == SIZE
                       and all(isinstance(line, list) and len(line) == SIZE for line in board))
        if not valid_board:
            return f"想把棋子落在{where}"
        if board[row][col] != 0:
            return f"想把棋子落在{where}（那里已经有棋子了）"
        flipped = self.flips_for(board, row, col, mover if pvp else HUMAN)
        if flipped:
            flipped_piece = ("白" if mover == BLACK else "黑") if pvp else "白"
            if pvp:
                black_name, white_name = self._pvp_names(data)
                name = black_name if mover == BLACK else white_name
                return f"{name}在{where}落子，翻转了 {len(flipped)} 枚{flipped_piece}子"
            return f"在{where}落子，翻转了 {len(flipped)} 枚{flipped_piece}子"
        return f"想把棋子落在{where}（这个位置不能落子）"

    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe fields; everything is copied."""
        pvp = bool(data.get("pvp"))
        board = data["board"]
        status = data["status"]
        next_turn = data["next"] if data["next"] in ("human", "ai") else "human"
        moves = data["moves"]
        if pvp:
            # In PvP the side to move may be either seat, so expose that side's
            # legal placements (never private AI data).  Frontend gates clicks
            # on ``my_turn``; spectators may see the same public board.
            active_player = HUMAN if next_turn == "human" else AI
            legal = ([{"row": row, "col": col} for row, col in self.legal_moves(board, active_player)]
                     if status == "playing" else [])
        else:
            human_turn = status == "playing" and next_turn == "human"
            legal = [{"row": row, "col": col} for row, col in self.legal_moves(board, HUMAN)] if human_turn else []
        last_move = None
        if moves:
            last = moves[-1]
            last_move = {
                "player": last["player"],
                "row": last["row"],
                "col": last["col"],
                "flipped": [{"row": item["row"], "col": item["col"]}
                            for item in last.get("flipped", [])],
            }
        last_pass = data.get("last_pass")
        if last_pass not in ("human", "ai") or status != "playing":
            last_pass = None
        view = {
            "board": [list(line) for line in board],
            "next": next_turn,
            "move_count": len(moves),
            "legal_moves": legal,
            "disc_counts": self.disc_counts(board),
            "last_move": last_move,
            "last_pass": last_pass,
            "status": status,
            "recent_moves": [self._describe_move(move) for move in moves[-6:]],
            "rules": self.instructions(data),
            "coordinates": ("行 1–8 从上到下，列 1–8 从左到右；0=空位，1=黑子（席 0），2=白子（席 1）"
                            if pvp else
                            "行 1–8 从上到下，列 1–8 从左到右；0=空位，1=你（黑子），2=伙伴（白子）"),
        }
        if pvp:
            view["pvp"] = True
            view["seat_names"] = list(self._pvp_names(data))
        return view

    def scene_details(self, view):
        """Committed facts about the last moves and final disc counts for chat."""
        if not isinstance(view, dict) or not view:
            return None
        status = view.get("status", "playing")
        if status not in {"playing", "user_won", "bot_won", "draw", "stopped"}:
            status = "playing"
        next_turn = view.get("next") if view.get("next") in ("human", "ai") else "human"
        move_count = view.get("move_count")
        if type(move_count) is not int or move_count < 0:
            move_count = 0

        black = white = None
        counts = view.get("disc_counts")
        if isinstance(counts, dict):
            raw_black, raw_white = counts.get("black"), counts.get("white")
            if type(raw_black) is int and type(raw_white) is int and raw_black >= 0 and raw_white >= 0:
                black, white = raw_black, raw_white
        if black is None or white is None:
            board = view.get("board")
            if isinstance(board, list):
                tally = {"black": 0, "white": 0}
                for line in board:
                    if not isinstance(line, list):
                        continue
                    for value in line:
                        if value == BLACK:
                            tally["black"] += 1
                        elif value == WHITE:
                            tally["white"] += 1
                black, white = tally["black"], tally["white"]
            else:
                black, white = 0, 0

        recent = []
        raw_recent = view.get("recent_moves")
        if isinstance(raw_recent, list):
            for item in raw_recent[-6:]:
                if not isinstance(item, dict):
                    continue
                row, col = item.get("row"), item.get("col")
                if type(row) is not int or type(col) is not int:
                    continue
                if not (0 <= row < SIZE and 0 <= col < SIZE):
                    continue
                actor = "ai" if item.get("actor") == "ai" or item.get("player") == AI else "human"
                raw_flipped = item.get("flipped")
                flipped = (raw_flipped if type(raw_flipped) is int and raw_flipped >= 0
                           else len(raw_flipped) if isinstance(raw_flipped, list) else 0)
                recent.append({
                    "actor": actor,
                    "piece": "白子" if actor == "ai" else "黑子",
                    "row": row,
                    "col": col,
                    "label": f"第 {row + 1} 行第 {col + 1} 列",
                    "flipped": flipped,
                })

        last = None
        raw_last = view.get("last_move")
        if isinstance(raw_last, dict):
            row, col = raw_last.get("row"), raw_last.get("col")
            player = raw_last.get("player")
            if (type(row) is int and type(col) is int and 0 <= row < SIZE and 0 <= col < SIZE
                    and (player in (HUMAN, AI) or raw_last.get("actor") in ("human", "ai"))):
                actor = "ai" if player == AI or raw_last.get("actor") == "ai" else "human"
                raw_flipped = raw_last.get("flipped")
                flipped = (raw_flipped if type(raw_flipped) is int and raw_flipped >= 0
                           else len(raw_flipped) if isinstance(raw_flipped, list) else 0)
                last = {
                    "actor": actor,
                    "piece": "白子" if actor == "ai" else "黑子",
                    "row": row,
                    "col": col,
                    "label": f"第 {row + 1} 行第 {col + 1} 列",
                    "flipped": flipped,
                }
        if last is None and recent:
            last = dict(recent[-1])

        pvp = bool(view.get("pvp"))
        if pvp:
            black_name, white_name = self._pvp_names(view)
            if status == "user_won":
                summary = (f"黑白棋：共 {move_count} 手，{black_name}（黑子）以 {black} 比 {white} 赢下这局。")
            elif status == "bot_won":
                summary = (f"黑白棋：共 {move_count} 手，{white_name}（白子）以 {white} 比 {black} 赢下这局。")
            elif status == "draw":
                summary = f"黑白棋：共 {move_count} 手，黑子 {black} 枚、白子 {white} 枚，双方和棋。"
            elif status == "stopped":
                summary = f"黑白棋：共 {move_count} 手，这局已收起，未分胜负。"
            else:
                turn_name = black_name if next_turn == "human" else white_name
                turn_piece = "黑子" if next_turn == "human" else "白子"
                summary = (f"黑白棋：共 {move_count} 手，轮到{turn_name}（{turn_piece}）落子，"
                           f"当前黑子 {black} 枚、白子 {white} 枚。")
        elif status == "user_won":
            summary = f"黑白棋：共 {move_count} 手，用户（黑子）以 {black} 比 {white} 赢下这局。"
        elif status == "bot_won":
            summary = f"黑白棋：共 {move_count} 手，AI伙伴（白子）以 {white} 比 {black} 赢下这局。"
        elif status == "draw":
            summary = f"黑白棋：共 {move_count} 手，黑子 {black} 枚、白子 {white} 枚，双方和棋。"
        elif status == "stopped":
            summary = f"黑白棋：共 {move_count} 手，用户结束了这局，未分胜负。"
        else:
            turn_text = "用户" if next_turn == "human" else "AI伙伴"
            summary = (f"黑白棋：共 {move_count} 手，轮到{turn_text}落子，"
                       f"当前黑子 {black} 枚、白子 {white} 枚。")

        details = {
            "summary": summary,
            "move_count": move_count,
            "next": next_turn,
            "status": status,
            "disc_counts": {"black": black, "white": white},
            "recent_moves": recent,
        }
        if last is not None:
            details["last_move"] = last
            details["summary"] += f"最近一手：{last['piece']}落在{last['label']}，翻转 {last['flipped']} 枚。"
        return details
