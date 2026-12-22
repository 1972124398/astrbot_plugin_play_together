"""Connect Four rules and a local alpha-beta opponent.

The browser submits only ``{"col": n}`` (0-based, left to right).  Gravity,
legality, win detection and the AI decision all live here, so the companion
never has to ask a language model for a legal move.  ``public`` is an explicit
allowlist: search scores, node counts and tie-breaking never leave this module.
"""

import asyncio
import json

from .game_api import BOARD_GAMES, Game, Turn

WIDTH = 7
HEIGHT = 6
COLUMN_ORDER = (3, 2, 4, 1, 5, 0, 6)
DIRECTIONS = ((1, 0), (0, 1), (1, 1), (1, -1))
WIN_SCORE = 1_000_000


def _window_masks():
    """Every playable four-cell window as a bit mask (69 windows on 7x6).

    A column occupies seven bits: six playable rows plus a top sentinel bit
    that is always zero.  The sentinel keeps horizontal and diagonal shifts
    from wrapping between columns.
    """
    masks = []
    for col in range(WIDTH):
        for row in range(HEIGHT):
            for dc, dr in DIRECTIONS:
                end_col, end_row = col + 3 * dc, row + 3 * dr
                if not (0 <= end_col < WIDTH and 0 <= end_row < HEIGHT):
                    continue
                mask = 0
                for step in range(4):
                    mask |= 1 << ((col + step * dc) * 7 + (row + step * dr))
                masks.append(mask)
    return tuple(masks)


_WINDOWS = _window_masks()
_COL_MASKS = tuple(((1 << HEIGHT) - 1) << (col * 7) for col in range(WIDTH))
_TOP_BITS = tuple(1 << (col * 7 + HEIGHT - 1) for col in range(WIDTH))
_CENTER_MASK = _COL_MASKS[3]
_NEAR_CENTER_MASK = _COL_MASKS[2] | _COL_MASKS[4]


class _SearchAbort(Exception):
    """Raised internally when the node budget for an iteration is spent."""


class ConnectFourGame(Game):
    companion_speech = True
    player_roles = {"human": "用户玩家执琥珀子，先手", "ai": "你，AI伙伴执月白子，后手"}
    name = "四子棋"
    short_name = "四子棋"
    aliases = {"connect_four", "connect-four", "connect four", "connect4",
               "四子棋", "四连棋", "四子连珠", "连四"}
    description = "你执琥珀子先手，我执月白子后手。四子连成一线，落子声里聊两句。"
    icon = "四"
    category = BOARD_GAMES
    duration = "3–10 分钟"
    web_script = "games/connect-four.js"
    quick_messages = (
        ("这步怎么样？", "你觉得我刚才这一步怎么样？"),
        ("怎么破你？", "你刚才那步有什么打算？我想听听思路，先别替我落子。"),
        ("别放水哦", "认真一点，别故意让我，我想好好和你下一局。"),
    )

    # Local search settings.  Iterative deepening stops at SEARCH_DEPTH or when
    # NODE_LIMIT is reached, keeping a reply comfortably interactive on phones.
    SEARCH_DEPTH = 7
    NODE_LIMIT = 12000
    AI_DELAY = 0.45

    # ------------------------------------------------------------------- pvp
    @staticmethod
    def _is_pvp(data):
        """Whether this room is a two-seat PvP match (core injects ``pvp``)."""
        return isinstance(data, dict) and bool(data.get("pvp"))

    @staticmethod
    def _clean_seat_names(value):
        """Return exactly two trimmed seat names, keeping blanks as blanks."""
        names = []
        if isinstance(value, (list, tuple)):
            for item in list(value)[:2]:
                names.append(item.strip() if isinstance(item, str) and item.strip() else "")
        while len(names) < 2:
            names.append("")
        return names

    @classmethod
    def _seat_names(cls, data):
        """Human-readable names for seat 0 (amber) and seat 1 (moon-white)."""
        names = cls._clean_seat_names(data.get("seat_names") if isinstance(data, dict) else None)
        return [names[0] or "玩家 1", names[1] or "玩家 2"]

    @classmethod
    def _seat_label(cls, data, seat):
        return cls._seat_names(data)[0 if seat == 0 else 1]

    # -------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        data = {
            "board": [[0] * WIDTH for _ in range(HEIGHT)],
            "next": "human",
            "moves": [],
            "winning_cells": [],
            "status": "playing",
        }
        # Core injects ``pvp``/``seat_names`` after ``start``; accepting them
        # from the config too keeps rematch/restart helpers from dropping them.
        if isinstance(config, dict) and config.get("pvp"):
            data["pvp"] = True
            names = self._clean_seat_names(config.get("seat_names"))
            if any(names):
                data["seat_names"] = names
        return data

    def restart(self, config, rng, previous_view):
        data = self.start(config, rng)
        previous = previous_view if isinstance(previous_view, dict) else {}
        if previous.get("pvp"):
            data["pvp"] = True
            if not any(self._clean_seat_names(data.get("seat_names"))):
                names = self._clean_seat_names(previous.get("seat_names"))
                if any(names):
                    data["seat_names"] = names
        return data

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    def opening(self, data):
        if self._is_pvp(data):
            first, second = self._seat_names(data)
            return Turn(
                f"双人四子棋开始：{first} 执琥珀子先手，{second} 执月白子后手。"
                "棋盘 7 列 6 行，点任意一列，棋子会顺着重力落到那一列最低的空位。"
                "横、竖或斜线先连成四子就赢；42 个格子下满还没人连成四子，就是和棋。",
                generated=True,
            )
        return Turn(
            "来下四子棋吧！你执琥珀子先手，我执月白子后手。棋盘 7 列 6 行，"
            "点任意一列，棋子会顺着重力落到那一列最低的空位。横、竖或斜线先连成四子就赢；"
            "42 个格子下满还没人连成四子，就是和棋。"
        )

    def instructions(self, data):
        if self._is_pvp(data):
            first, second = self._seat_names(data)
            return (f"双人四子棋（7 列 × 6 行）：{first} 执琥珀子先手，{second} 执月白子后手，"
                    "双方轮流点任意一列，棋子落到该列最低的空位。横、竖或任意一条斜线先连成四子者胜；"
                    "棋盘下满仍无人连成四子为和棋。")
        return ("7 列 × 6 行四子棋：你执琥珀子先手，伙伴执月白子后手；点任意一列，"
                "棋子落到该列最低的空位。横、竖或任意一条斜线先连成四子者胜；"
                "棋盘下满仍无人连成四子为和棋。落子后伙伴会自动应手，等待期间仍可聊天。")

    # ---------------------------------------------------------------- parsing
    @staticmethod
    def parse_column(text):
        """Return the 0-based column in a ``{"col": n}`` payload, else None."""
        if isinstance(text, dict):
            action = text
        else:
            try:
                action = json.loads(text)
            except (TypeError, ValueError):
                return None
        if not isinstance(action, dict):
            return None
        col = action.get("col")
        if type(col) is not int or not 0 <= col < WIDTH:
            return None
        return col

    @staticmethod
    def landing_row(board, col):
        """Lowest empty row in ``col`` (0 is the top row), or None when full."""
        if type(col) is not int or not 0 <= col < WIDTH:
            return None
        if not isinstance(board, list) or len(board) != HEIGHT:
            return None
        if any(not isinstance(row, list) or len(row) != WIDTH for row in board):
            return None
        for row in range(HEIGHT - 1, -1, -1):
            if not board[row][col]:
                return row
        return None

    def legal_columns(self, board):
        if not isinstance(board, list) or len(board) != HEIGHT:
            return []
        return [col for col in range(WIDTH) if self.landing_row(board, col) is not None]

    # ------------------------------------------------------------------- rules
    def winning_cells(self, board, col, row, player):
        """Return every four-cell window completed by the stone at (col, row).

        A run longer than four counts as a win; the highlighted window is four
        contiguous cells that include the newly placed stone.  If one drop
        completes two lines at once, the union of both windows is returned.
        """
        cells, seen = [], set()
        for dc, dr in DIRECTIONS:
            run = []
            c, r = col, row
            while 0 <= c < WIDTH and 0 <= r < HEIGHT and board[r][c] == player:
                run.append((c, r))
                c, r = c - dc, r - dr
            run.reverse()
            c, r = col + dc, row + dr
            while 0 <= c < WIDTH and 0 <= r < HEIGHT and board[r][c] == player:
                run.append((c, r))
                c, r = c + dc, r + dr
            if len(run) < 4:
                continue
            index = run.index((col, row))
            start = max(0, min(index, len(run) - 4))
            for cell in run[start:start + 4]:
                if cell not in seen:
                    seen.add(cell)
                    cells.append([cell[0], cell[1]])
        return cells

    def place(self, data, col, player):
        """Drop ``player``'s stone into ``col``.  None continues the game."""
        pvp = self._is_pvp(data)
        board = data["board"]
        row = self.landing_row(board, col)
        if row is None:
            return None
        board[row][col] = player
        data["moves"].append({"player": player, "col": col, "row": row})
        winning = self.winning_cells(board, col, row, player)
        data["winning_cells"] = winning
        if winning:
            if player == 1:
                data["status"], data["next"] = "user_won", "ai"
                if pvp:
                    winner = self._seat_label(data, 0)
                    return Turn(
                        f"{winner}在第 {col + 1} 列落子，四子连成一线，拿下这局！"
                        "点“再来一局”两位可以再战一盘。",
                        "impressed", True, "user_won", generated=True,
                    )
                return Turn(
                    f"你在第 {col + 1} 列落子，四子连成一线！这局你赢了，漂亮。"
                    "点“再来一局”我们再来一盘。",
                    "impressed", True, "user_won", generated=True,
                )
            data["status"], data["next"] = "bot_won", "human"
            if pvp:
                winner = self._seat_label(data, 1)
                return Turn(
                    f"{winner}在第 {col + 1} 列落子，四子连成一线，拿下这局！"
                    "点“再来一局”两位可以再战一盘。",
                    "playful", True, "bot_won", generated=True,
                )
            return Turn(
                f"我在第 {col + 1} 列落子，四子连成一线！这局我先拿下了。"
                "点“再来一局”再战一盘？",
                "smug", True, "bot_won", generated=True,
            )
        if not self.legal_columns(board):
            data["status"] = "draw"
            data["next"] = "ai" if player == 1 else "human"
            if pvp:
                return Turn(
                    "棋盘下满了，谁也没能连成四子，这局和棋。点“再来一局”两位可以重新开始。",
                    "relaxed", True, "draw", generated=True,
                )
            return Turn(
                "棋盘下满了，谁也没能连成四子，这局和棋。我们谁也没轻易让步呢。"
                "点“再来一局”可以重新开始。",
                "relaxed", True, "draw", generated=True,
            )
        data["next"] = "ai" if player == 1 else "human"
        return None

    def advance(self, data, text, rng):
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        if self._is_pvp(data):
            # Core has already checked that the sender owns the seat to move.
            # Here ``next`` alone picks the stone: human = seat 0 (amber),
            # ai = seat 1 (moon-white).  Both sides are human players in PvP.
            side = data.get("next")
            if side not in ("human", "ai"):
                return Turn("还没轮到可以落子的一方，请稍候。", generated=True)
            player = 1 if side == "human" else 2
            col = self.parse_column(text)
            if col is None:
                return Turn("选 1 到 7 之间的一列吧。", generated=True)
            board = data["board"]
            row = self.landing_row(board, col)
            if row is None:
                return Turn(f"第 {col + 1} 列已经满了，换一列试试。", generated=True)
            result = self.place(data, col, player)
            if result is not None:
                return result
            first, second = self._seat_names(data)
            mover, other = (first, second) if player == 1 else (second, first)
            return Turn(
                f"{mover}在第 {col + 1} 列落子，棋子落在第 {row + 1} 行。轮到{other}。",
                generated=True,
            )
        if data.get("next") != "human":
            return Turn("等我落好这一手，就轮到你了。", generated=True)
        col = self.parse_column(text)
        if col is None:
            return Turn("选 1 到 7 之间的一列吧。", generated=True)
        board = data["board"]
        row = self.landing_row(board, col)
        if row is None:
            return Turn(f"第 {col + 1} 列已经满了，换一列试试。", generated=True)
        result = self.place(data, col, 1)
        if result is not None:
            return result
        return Turn(f"你在第 {col + 1} 列落子，棋子落在第 {row + 1} 行。轮到我想一想。", generated=True)

    # ---------------------------------------------------------------------- AI
    @staticmethod
    def _has_won(bits):
        for shift in (1, 7, 6, 8):
            pair = bits & (bits >> shift)
            if pair & (pair >> (2 * shift)):
                return True
        return False

    @staticmethod
    def _bitboards(board):
        """Encode a public 6x7 board (row 0 at the top) as two bitboards."""
        first = second = 0
        for row_index in range(HEIGHT):
            row = board[row_index]
            for col in range(WIDTH):
                value = row[col]
                if value == 1:
                    first |= 1 << (col * 7 + (HEIGHT - 1 - row_index))
                elif value == 2:
                    second |= 1 << (col * 7 + (HEIGHT - 1 - row_index))
        return first, second

    @staticmethod
    def _evaluate(own, opp):
        """Quiet-position score from ``own``'s point of view.

        Four-cell windows are valued by how many stones each side has in them:
        open threes are worth far more than loose pairs.  Opponent threats are
        weighted a little more heavily so a horizon cut never looks carefree.
        """
        score = 0
        for mask in _WINDOWS:
            mine = (own & mask).bit_count()
            theirs = (opp & mask).bit_count()
            if theirs == 0:
                if mine == 3:
                    score += 26
                elif mine == 2:
                    score += 5
                elif mine == 1:
                    score += 1
            elif mine == 0:
                if theirs == 3:
                    score -= 32
                elif theirs == 2:
                    score -= 5
                elif theirs == 1:
                    score -= 1
        score += 4 * ((own & _CENTER_MASK).bit_count() - (opp & _CENTER_MASK).bit_count())
        score += ((own & _NEAR_CENTER_MASK).bit_count() - (opp & _NEAR_CENTER_MASK).bit_count())
        return score

    def best_move(self, board, player=2, max_depth=None, node_limit=None):
        """Choose a legal column for ``player``.

        Returns ``(column, score, nodes)``.  Immediate wins and blocks are
        resolved first, then iterative-deepening negamax with alpha-beta runs
        under a strict node budget.  ``nodes`` never exceeds ``node_limit``;
        the chosen column is always legal (None only on a full board).
        """
        node_limit = self.NODE_LIMIT if node_limit is None else max(1, int(node_limit))
        max_depth = self.SEARCH_DEPTH if max_depth is None else max(0, int(max_depth))
        first, second = self._bitboards(board)
        own, opp = (first, second) if player == 1 else (second, first)
        occupied = own | opp
        columns = [col for col in COLUMN_ORDER if not occupied & _TOP_BITS[col]]
        if not columns:
            return None, 0, 0

        def drop_bit(col):
            return 1 << (col * 7 + (occupied & _COL_MASKS[col]).bit_count())

        # A winning drop beats everything, including blocking.
        for col in columns:
            if self._has_won(own | drop_bit(col)):
                return col, WIN_SCORE, 0
        threats = [col for col in columns if self._has_won(opp | drop_bit(col))]
        if len(threats) == 1:
            return threats[0], 0, 0
        if threats:
            # Two separate winning columns cannot both be blocked; prolong the
            # game with the most central block instead of pretending otherwise.
            return threats[0], -WIN_SCORE // 2, 0

        nodes = [0]
        infinity = WIN_SCORE + 10_000

        def negamax(own, opp, depth, alpha, beta, ply):
            if nodes[0] >= node_limit:
                raise _SearchAbort
            nodes[0] += 1
            occupied = own | opp
            if occupied.bit_count() == WIDTH * HEIGHT:
                return 0
            if depth <= 0:
                return self._evaluate(own, opp)
            best = -infinity
            for col in COLUMN_ORDER:
                if occupied & _TOP_BITS[col]:
                    continue
                bit = 1 << (col * 7 + (occupied & _COL_MASKS[col]).bit_count())
                own_next = own | bit
                if self._has_won(own_next):
                    return WIN_SCORE - ply
                score = -negamax(opp, own_next, depth - 1, -beta, -alpha, ply + 1)
                if score > best:
                    best = score
                    if score > alpha:
                        alpha = score
                        if alpha >= beta:
                            break
            return best

        best_col, best_score = columns[0], 0
        root_columns = list(columns)
        for depth in range(1, max_depth + 1):
            try:
                alpha, beta = -infinity, infinity
                local_col, local_score = None, -infinity
                for col in root_columns:
                    bit = 1 << (col * 7 + (occupied & _COL_MASKS[col]).bit_count())
                    own_next = own | bit
                    if self._has_won(own_next):
                        score = WIN_SCORE - 1
                    else:
                        score = -negamax(opp, own_next, depth - 1, -beta, -alpha, 1)
                    if score > local_score:
                        local_score, local_col = score, col
                    if score > alpha:
                        alpha = score
                best_col, best_score = local_col, local_score
                # Search the previous best first next time: cheap, effective
                # move ordering that keeps alpha-beta cutoffs high.
                root_columns.remove(best_col)
                root_columns.insert(0, best_col)
                if best_score >= WIN_SCORE - 100:
                    break
            except _SearchAbort:
                break
        return best_col, best_score, nodes[0]

    def ai_delay(self, data):
        if self._is_pvp(data):
            return None
        if data.get("status", "playing") != "playing":
            return None
        return self.AI_DELAY if data.get("next") == "ai" else None

    async def ai_turn(self, data, rng, speak):
        """Play one local move for the companion; ``speak`` is never required."""
        if self._is_pvp(data):
            # PvP never schedules an AI job; stay harmless if anything calls us.
            return Turn("双人对战由两位玩家轮流落子，不需要自动代走。", generated=True)
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        if data.get("next") != "ai":
            return Turn("轮到你了，选一列落子吧。", generated=True)
        board = data["board"]
        legal = self.legal_columns(board)
        if not legal:
            data["status"], data["next"], data["winning_cells"] = "draw", "human", []
            return Turn("棋盘已经下满了，这局和棋。", "relaxed", True, "draw", generated=True)
        col, _score, _nodes = await asyncio.to_thread(self.best_move, board, 2)
        if col not in legal:  # The search is local, but never trust it blindly.
            col = next((value for value in COLUMN_ORDER if value in legal), legal[0])
        row = self.landing_row(board, col)
        result = self.place(data, col, 2)
        if result is not None:
            return result
        return Turn(f"我在第 {col + 1} 列落子，棋子落在第 {row + 1} 行。轮到你了。", generated=True)

    def hint(self, data):
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，想继续可以点“再来一局”。", "relaxed", generated=True)
        if self._is_pvp(data):
            side = data.get("next")
            if side not in ("human", "ai"):
                return Turn("现在还没有轮到可以落子的一方。", generated=True)
            player = 1 if side == "human" else 2
            board = data["board"]
            col, score, _nodes = self.best_move(board, player)
            if col is None:
                return Turn("棋盘已经下满，没有可以落子的地方了。", "relaxed", generated=True)
            row = self.landing_row(board, col)
            if score >= WIN_SCORE // 2:
                return Turn(f"可以看看第 {col + 1} 列：落下去就能连成四子。", generated=True)
            return Turn(f"可以看看第 {col + 1} 列，棋子会落在第 {row + 1} 行；"
                        "记得同时留意对方的四连威胁。", generated=True)
        if data.get("next") != "human":
            return Turn("等我把这一手落好，再给你提示。", generated=True)
        board = data["board"]
        col, score, _nodes = self.best_move(board, 1)
        if col is None:
            return Turn("棋盘已经下满，没有可以落子的地方了。", "relaxed", generated=True)
        row = self.landing_row(board, col)
        if score >= WIN_SCORE // 2:
            return Turn(f"看看第 {col + 1} 列：落下去就能连成四子。", generated=True)
        return Turn(f"可以看看第 {col + 1} 列，棋子会落在第 {row + 1} 行；"
                    "记得同时留意伙伴有没有要连成四子的地方。", generated=True)

    def concede(self, data):
        if self._is_pvp(data):
            status = data.get("status", "playing")
            if status != "playing":
                # Never overwrite an already-finished result (win, draw or stop).
                return Turn("这一局已经结束了，不用再认输啦。", "relaxed", True, status, generated=True)
            names = self._seat_names(data)
            if data.get("next") == "ai":
                # Seat 1 (moon-white) to move forfeits: seat 0 (amber) wins.
                loser, winner, outcome, next_turn = 1, 0, "user_won", "ai"
            else:
                # Seat 0 (amber) to move forfeits: seat 1 (moon-white) wins.
                loser, winner, outcome, next_turn = 0, 1, "bot_won", "human"
            data["status"], data["next"] = outcome, next_turn
            data["winning_cells"] = []
            moves = len(data.get("moves", []))
            tail = f"已经下了 {moves} 手。" if moves else "棋盘还没落子。"
            return Turn(
                f"{names[loser]}认输了，这局由{names[winner]}拿下。{tail}点“再来一局”可以重新开始。",
                "relaxed", True, outcome, generated=True,
            )
        moves = len(data.get("moves", []))
        data["status"] = "stopped"
        data["next"] = "human"
        data["winning_cells"] = []
        tail = (f"已经下了 {moves} 手。想再玩时点“再来一局”，我们重新摆一盘。"
                if moves else "棋盘还没落子。想玩时点“再来一局”就好。")
        return Turn("好，那这一局就先收在这里。" + tail, "relaxed", True, "stopped", generated=True)

    # ---------------------------------------------------------------- projection
    def describe_action(self, data, text):
        col = self.parse_column(text)
        if col is None:
            return "选择了一列（列号无效）"
        board = data.get("board") if isinstance(data, dict) else None
        prefix = ""
        if self._is_pvp(data):
            seat = 1 if data.get("next") == "ai" else 0
            prefix = f"{self._seat_label(data, seat)}（{'琥珀子' if seat == 0 else '月白子'}）"
        row = self.landing_row(board, col)
        if row is None:
            if isinstance(board, list) and len(board) == HEIGHT:
                return f"{prefix}想在第 {col + 1} 列落子（该列已满）"
            return f"{prefix}想在第 {col + 1} 列落子"
        return f"{prefix}在第 {col + 1} 列落子，棋子落在第 {row + 1} 行"

    @staticmethod
    def describe_move(move):
        player = move.get("player")
        col, row = move.get("col"), move.get("row")
        return {
            "player": player,
            "actor": "human" if player == 1 else "ai",
            "piece": "琥珀子" if player == 1 else "月白子",
            "col": col,
            "row": row,
            "label": f"第 {col + 1} 列第 {row + 1} 行",
        }

    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe fields; everything is copied."""
        board = data["board"]
        status = data["status"]
        next_turn = data["next"] if data["next"] in ("human", "ai") else "human"
        moves = data["moves"]
        pvp = self._is_pvp(data)
        # In PvP both sides are human seats, so legal columns are public on
        # either seat's turn (solo only exposes them while awaiting the user).
        legal = self.legal_columns(board) if status == "playing" and (pvp or next_turn == "human") else []
        coordinates = (
            "列 1–7 从左到右，行 1–6 从上到下；0=空位，1=琥珀子（先手），2=月白子（后手）"
            if pvp else
            "列 1–7 从左到右，行 1–6 从上到下；0=空位，1=你（琥珀子），2=伙伴（月白子）"
        )
        view = {
            "board": [row[:] for row in board],
            "next": next_turn,
            "move_count": len(moves),
            "legal_columns": legal,
            "last_move": dict(moves[-1]) if moves else None,
            "winning_cells": [list(cell) for cell in data.get("winning_cells", [])],
            "status": status,
            "recent_moves": [self.describe_move(move) for move in moves[-6:]],
            "rules": self.instructions(data),
            "coordinates": coordinates,
        }
        if pvp:
            view["pvp"] = True
            view["seat_names"] = self._seat_names(data)
        return view

    def scene_details(self, view):
        """Committed facts about the last moves and winning line for chat."""
        if not isinstance(view, dict) or not view:
            return None
        status = view.get("status", "playing")
        if status not in {"playing", "user_won", "bot_won", "draw", "stopped"}:
            status = "playing"
        next_turn = view.get("next") if view.get("next") in ("human", "ai") else "human"
        move_count = view.get("move_count")
        if type(move_count) is not int or move_count < 0:
            move_count = 0

        recent = []
        raw_recent = view.get("recent_moves")
        if isinstance(raw_recent, list):
            for item in raw_recent[-6:]:
                if not isinstance(item, dict):
                    continue
                col, row = item.get("col"), item.get("row")
                if type(col) is not int or type(row) is not int:
                    continue
                if not (0 <= col < WIDTH and 0 <= row < HEIGHT):
                    continue
                actor = "ai" if item.get("actor") == "ai" or item.get("player") == 2 else "human"
                recent.append({
                    "actor": actor,
                    "piece": "月白子" if actor == "ai" else "琥珀子",
                    "col": col,
                    "row": row,
                    "label": f"第 {col + 1} 列第 {row + 1} 行",
                })

        last = None
        raw_last = view.get("last_move")
        if isinstance(raw_last, dict):
            col, row = raw_last.get("col"), raw_last.get("row")
            if type(col) is int and type(row) is int and 0 <= col < WIDTH and 0 <= row < HEIGHT:
                actor = "ai" if raw_last.get("player") == 2 else "human"
                last = {"actor": actor, "piece": "月白子" if actor == "ai" else "琥珀子",
                        "col": col, "row": row, "label": f"第 {col + 1} 列第 {row + 1} 行"}
        if last is None and recent:
            last = dict(recent[-1])

        winning_line = []
        raw_winning = view.get("winning_cells")
        if isinstance(raw_winning, list):
            for cell in raw_winning:
                if isinstance(cell, (list, tuple)) and len(cell) == 2:
                    col, row = cell
                elif isinstance(cell, dict):
                    col, row = cell.get("col"), cell.get("row")
                else:
                    continue
                if type(col) is not int or type(row) is not int:
                    continue
                if 0 <= col < WIDTH and 0 <= row < HEIGHT:
                    label = f"第 {col + 1} 列第 {row + 1} 行"
                    if label not in winning_line:
                        winning_line.append(label)

        if view.get("pvp"):
            names = self._seat_names(view)
            raw_winning = view.get("winning_cells")
            four = isinstance(raw_winning, list) and bool(raw_winning)
            if status == "user_won":
                summary = (f"四子棋：共 {move_count} 手，{names[0]}（琥珀子）"
                           + ("连成四子，赢下这局。" if four else "赢下这局。"))
            elif status == "bot_won":
                summary = (f"四子棋：共 {move_count} 手，{names[1]}（月白子）"
                           + ("连成四子，赢下这局。" if four else "赢下这局。"))
            elif status == "draw":
                summary = f"四子棋：共 {move_count} 手，棋盘下满，双方和棋。"
            elif status == "stopped":
                summary = f"四子棋：共 {move_count} 手，对局已经收起，未分胜负。"
            else:
                turn_text = names[0] if next_turn == "human" else names[1]
                summary = f"四子棋：共 {move_count} 手，轮到{turn_text}落子，尚未分胜负。"
        elif status == "user_won":
            summary = f"四子棋：共 {move_count} 手，用户（琥珀子）连成四子，赢下这局。"
        elif status == "bot_won":
            summary = f"四子棋：共 {move_count} 手，AI伙伴（月白子）连成四子，赢下这局。"
        elif status == "draw":
            summary = f"四子棋：共 {move_count} 手，棋盘下满，双方和棋。"
        elif status == "stopped":
            summary = f"四子棋：共 {move_count} 手，用户结束了这局，未分胜负。"
        else:
            turn_text = "用户" if next_turn == "human" else "AI伙伴"
            summary = f"四子棋：共 {move_count} 手，轮到{turn_text}落子，尚未分胜负。"

        details = {
            "summary": summary,
            "move_count": move_count,
            "next": next_turn,
            "status": status,
            "recent_moves": recent,
        }
        if last is not None:
            details["last_move"] = last
            details["summary"] += f"最近一手：{last['piece']}落在{last['label']}。"
        if winning_line:
            details["winning_line"] = winning_line
            details["summary"] += "四连位置：" + "、".join(winning_line) + "。"
        return details
