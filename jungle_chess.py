"""斗兽棋（Jungle / Animal Chess）规则、本地 AI 与公开视图。

棋盘 9 行 × 7 列（``row`` 0 在上、8 在下；``col`` 0 在左、6 在右）。
玩家执红方（下方，先手），伙伴执蓝方（上方，本地 AI 后手）。

规则版本 ``jc-1.0``（与 ``instructions`` / 测试保持一致）：

* 移动：上下左右一格，不能斜走；不能进入自己的兽穴，也不能吃自己的棋子。
* 等级：象(8) > 狮(7) > 虎(6) > 豹(5) > 狼(4) > 狗(3) > 猫(2) > 鼠(1)。
  等级高吃等级低，同级不能互吃；**鼠吃象、象不能吃鼠**。
* 河流：仅鼠能进入；水中的鼠不能吃岸上的棋子，岸上的棋子也不能吃水中的鼠；
  **两只鼠都在水里时可以互吃**（同级互吃的唯一例外）。
* 跳河：狮、虎沿直线跳过整条河，落到对岸第一格；经过的河面格子里只要有
  任意棋子（合法局面中只可能是鼠）挡路就不能跳；落点为空或可吃的对方棋子。
* 陷阱：踩进**对方**陷阱的棋子等级视为 0，可以被对方任意棋子（包括鼠）吃掉，
  且自己在陷阱中不能吃子；离开即恢复。自己的棋子在己方陷阱不受影响。
* 胜负：进入对方兽穴立即获胜；吃光对方棋子获胜；轮到对方时对方没有任何
  合法走法，对方判负。本版本不设和棋 / 重复局面 / 步数上限。

模块只通过 :meth:`JungleChessGame.public` 的显式白名单向客户端和对话模型
暴露公开信息；搜索评分、节点数、着法排序等内部状态不会离开本模块。
"""

from __future__ import annotations

import asyncio
import json
import time

from .game_api import BOARD_GAMES, Game, Turn

ROWS = 9
COLS = 7
HUMAN = "human"
AI = "ai"
SIDES = (HUMAN, AI)
OPPONENT = {HUMAN: AI, AI: HUMAN}

RULES_VERSION = "jc-1.0"

# 棋子等级（数字越大越强）。鼠可以吃象，象不能吃鼠。
RANK = {"rat": 1, "cat": 2, "dog": 3, "wolf": 4, "leopard": 5, "tiger": 6, "lion": 7, "elephant": 8}
LABEL = {"rat": "鼠", "cat": "猫", "dog": "狗", "wolf": "狼", "leopard": "豹", "tiger": "虎", "lion": "狮", "elephant": "象"}
PIECE_KINDS = tuple(RANK)
# 子力价值（AI 评估用；鼠因能入水、吃象而略高于猫狗）。
VALUE = {"rat": 200, "cat": 120, "dog": 160, "wolf": 230, "leopard": 310, "tiger": 430, "lion": 490, "elephant": 530}
JUMPS_KINDS = frozenset({"lion", "tiger"})

# 双方的兽穴（自己的兽穴不可进入；进入对方的兽穴立即获胜）。
DEN = {HUMAN: (8, 3), AI: (0, 3)}
# 双方的陷阱（进入对方陷阱的棋子等级视为 0）。
TRAPS = {
    HUMAN: frozenset({(8, 2), (8, 4), (7, 3)}),
    AI: frozenset({(0, 2), (0, 4), (1, 3)}),
}
DIRECTIONS = ((-1, 0), (1, 0), (0, -1), (0, 1))

# 初始摆法（row, col, side, kind）：上方蓝方（AI）8 子，下方红方（人类）8 子。
INITIAL = (
    (0, 0, AI, "lion"), (0, 6, AI, "tiger"), (1, 1, AI, "dog"), (1, 5, AI, "cat"),
    (2, 0, AI, "rat"), (2, 2, AI, "leopard"), (2, 4, AI, "wolf"), (2, 6, AI, "elephant"),
    (8, 0, HUMAN, "tiger"), (8, 6, HUMAN, "lion"), (7, 1, HUMAN, "cat"), (7, 5, HUMAN, "dog"),
    (6, 0, HUMAN, "elephant"), (6, 2, HUMAN, "wolf"), (6, 4, HUMAN, "leopard"), (6, 6, HUMAN, "rat"),
)

# 河流：第 3–5 行、第 1–2 列与第 4–5 列（第 0/3/6 列始终是陆地）。
WATER = tuple(tuple(3 <= r <= 5 and c in (1, 2, 4, 5) for c in range(COLS)) for r in range(ROWS))
TRAP_OWNER = tuple(tuple(next((side for side, cells in TRAPS.items() if (r, c) in cells), None)
                         for c in range(COLS)) for r in range(ROWS))
NEIGHBORS = tuple(tuple(tuple((r + dr, c + dc) for dr, dc in DIRECTIONS
                              if 0 <= r + dr < ROWS and 0 <= c + dc < COLS)
                        for c in range(COLS)) for r in range(ROWS))


def _build_jumps():
    """Precompute lion/tiger river jumps.

    ``JUMPS[r][c]`` holds ``(to_row, to_col, path_cells)`` for every straight
    direction in which the adjacent square is water and the first non-water
    square lies on the board.  ``path_cells`` are the river cells crossed.
    """
    table = []
    for r in range(ROWS):
        row = []
        for c in range(COLS):
            options = []
            if not WATER[r][c]:
                for dr, dc in DIRECTIONS:
                    nr, nc = r + dr, c + dc
                    if not (0 <= nr < ROWS and 0 <= nc < COLS) or not WATER[nr][nc]:
                        continue
                    path = []
                    tr, tc = nr, nc
                    while 0 <= tr < ROWS and 0 <= tc < COLS and WATER[tr][tc]:
                        path.append((tr, tc))
                        tr += dr
                        tc += dc
                    if 0 <= tr < ROWS and 0 <= tc < COLS and not WATER[tr][tc]:
                        options.append((tr, tc, tuple(path)))
            row.append(tuple(options))
        table.append(tuple(row))
    return tuple(table)


JUMPS = _build_jumps()
_COL_LETTERS = "ABCDEFG"
WIN_SCORE = 1_000_000


def coord(row, col):
    """Human coordinate: columns A–G left→right, rows 1–9 top→bottom."""
    return f"{_COL_LETTERS[col]}{row + 1}"


def is_water(row, col):
    return 0 <= row < ROWS and 0 <= col < COLS and WATER[row][col]


def _member(value, collection):
    """Membership test that tolerates malformed, unhashable view values."""
    return isinstance(value, str) and value in collection


class _SearchAbort(Exception):
    """Raised internally when the node/time budget for a search is spent."""


def _empty_board():
    return [[None] * COLS for _ in range(ROWS)]


def _cell(side, kind):
    return {"side": side, "kind": kind}


class JungleChessGame(Game):
    companion_speech = True
    player_roles = {"human": "用户玩家执红方（下方，先手）", "ai": "你，AI伙伴执蓝方（上方，后手）"}
    name = "斗兽棋"
    short_name = "斗兽棋"
    aliases = {"jungle_chess", "jungle-chess", "junglechess", "斗兽棋", "兽棋", "动物棋",
               "jungle chess", "dou shou qi", "jungle"}
    description = "你执红方先手，我执蓝方后手。象狮虎豹狼狗猫鼠，过河、陷阱、兽穴，慢慢下。"
    icon = "兽"
    category = BOARD_GAMES
    duration = "5–15 分钟"
    web_script = "games/jungle-chess.js"
    quick_messages = (
        ("这步怎么样？", "你觉得我刚才这一步怎么样？"),
        ("有什么套路？", "斗兽棋有哪些容易忽略的规则或套路？先聊聊思路，不要替我走棋。"),
        ("怎么防鼠？", "我的鼠要是游过河来该怎么办？先说说看法，别直接替我走。"),
        ("别放水哦", "认真一点，别故意让我，我想好好和你下一局。"),
    )

    # 本地搜索预算：迭代加深 + alpha-beta + 吃子静态搜索（quiescence），
    # 只用节点上限保证有界与确定性（不依赖随机数或模型）。
    SEARCH_DEPTH = 4
    NODE_LIMIT = 8000
    QUIESCENCE_DEPTH = 3
    HINT_DEPTH = 3
    HINT_NODES = 2500
    AI_DELAY = 0.45

    # ------------------------------------------------------------------ lifecycle
    def start(self, config, rng):
        board = _empty_board()
        for r, c, side, kind in INITIAL:
            board[r][c] = _cell(side, kind)
        data = {"board": board, "next": HUMAN, "moves": [], "status": "playing", "winning_reason": ""}
        # Core injects ``pvp`` / ``seat_names`` after ``start``; accepting them
        # via the config as well keeps rematch helpers from dropping the
        # metadata.  A plain solo start never gets PvP keys.
        if isinstance(config, dict) and config.get("pvp"):
            data["pvp"] = True
            names = self._clean_seat_names(config.get("seat_names"))
            if names is not None:
                data["seat_names"] = names
        return data

    def restart(self, config, rng, previous_view=None):
        # A fresh game never trusts or reuses anything from the previous view.
        data = self.start(config, rng)
        # Only an explicitly PvP restart may recover seat names from the
        # previous public view.  A solo restart after an old PvP room (whose
        # view carries ``pvp``) must stay solo.
        if self._pvp(data) and "seat_names" not in data and isinstance(previous_view, dict):
            if previous_view.get("pvp"):
                names = self._clean_seat_names(previous_view.get("seat_names"))
                if names is not None:
                    data["seat_names"] = names
        return data

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    # ----------------------------------------------------------------------- pvp
    @staticmethod
    def _pvp(data):
        """Whether ``data`` belongs to a two-human room (core injects the flags)."""
        return isinstance(data, dict) and bool(data.get("pvp"))

    @staticmethod
    def _side_label(side):
        return "红方" if side == HUMAN else "蓝方"

    def _seat_names(self, data):
        """Seat names injected by core for PvP, with neutral fallbacks."""
        raw = data.get("seat_names") if isinstance(data, dict) else None
        names = []
        for index, fallback in enumerate(("红方玩家", "蓝方玩家")):
            value = raw[index] if isinstance(raw, (list, tuple)) and len(raw) > index else None
            if isinstance(value, str) and value.strip():
                names.append(value.strip())
            else:
                names.append(fallback)
        return names

    @staticmethod
    def _clean_seat_names(value):
        """Return exactly two trimmed names, or ``None`` when unusable."""
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            return None
        if not all(isinstance(name, str) and name.strip() for name in value):
            return None
        return [value[0].strip(), value[1].strip()]

    def _seat_name(self, data, side):
        return self._seat_names(data)[0 if side == HUMAN else 1]

    def opening(self, data):
        if self._pvp(data):
            first, second = self._seat_names(data)
            return Turn(
                f"双人斗兽棋开始：{first} 执红方在下方先手，{second} 执蓝方在上方后手。"
                "点自己的棋子，再点亮起的落点。每步上下左右走一格；等级高的吃等级低的，同级不能互吃，"
                "鼠可以吃象、象不能吃鼠。只有鼠能下河，水里的鼠不能吃岸上的棋子；狮、虎能跳过整条河，"
                "但河里有鼠挡着就跳不过去。踩进对方陷阱的棋子会暂时变成 0 级；谁先踏进对方兽穴就赢，"
                "吃光对方棋子或让对方无子可走也算赢。这一版没有和棋。两位轮流亲自落子，没有自动应手，慢慢想。"
            )
        return Turn(
            "来下斗兽棋吧！你执红方在下、先走，我执蓝方在上、后走。"
            "点自己的棋子，再点亮起的落点。每步上下左右走一格；等级高的吃等级低的，同级不能互吃，"
            "鼠可以吃象、象不能吃鼠。只有鼠能下河，水里的鼠不能吃岸上的棋子；狮、虎能跳过整条河，"
            "但河里有鼠挡着就跳不过去。踩进对方陷阱的棋子会暂时变成 0 级；谁先踏进对方兽穴就赢，"
            "吃光对方棋子或让对方无子可走也算赢。这一版没有和棋，慢慢想。"
        )

    def instructions(self, data):
        if self._pvp(data):
            first, second = self._seat_names(data)
            return (
                "斗兽棋（Jungle / Animal Chess，规则版本 jc-1.0；双人对战）。棋盘 7 列 × 9 行："
                f"席 0「{first}」在下方执红方先走（兽穴 D9，陷阱 C9、E9、D8），"
                f"席 1「{second}」在上方执蓝方后走（兽穴 D1，陷阱 C1、E1、D2）。"
                "行棋：每步沿上下左右走一格，不能斜走；落点须为空或可吃的对方棋子；不能吃自己的棋子，也不能走进自己的兽穴。"
                "等级：象(8) > 狮(7) > 虎(6) > 豹(5) > 狼(4) > 狗(3) > 猫(2) > 鼠(1)；等级高可吃等级低，同级不能互吃；"
                "鼠可以吃象，象不能吃鼠。河流：只有鼠能进入河流；水中的鼠不能吃岸上的棋子，岸上的棋子（含岸上的鼠）"
                "也不能吃水中的鼠；两只鼠都在水里时可以互吃。跳河：狮、虎可以沿上下或左右直线跳过整条河，落到对岸第一格；"
                "河面路径中只要有鼠（无论哪方）挡路就不能跳；落点为空或可吃的对方棋子。"
                "陷阱：踩进对方陷阱的棋子等级视为 0，可被对方任意棋子（包括鼠）吃掉，且在陷阱里吃不了任何棋子；"
                "离开对方陷阱即恢复等级；自己的棋子在己方陷阱不受影响。"
                "胜负：进入对方兽穴立即获胜；吃光对方棋子获胜；轮到某方走时该方没有任何合法走法，该方判负。"
                "本规则版本不设和棋、重复局面或步数上限。双人对战中双方轮流亲自落子，没有自动应手，也没有 AI 代走。"
            )
        return (
            "斗兽棋（Jungle / Animal Chess，规则版本 jc-1.0）。棋盘 7 列 × 9 行："
        "你在下方执红方先走（兽穴 D9，陷阱 C9、E9、D8），伙伴在上方执蓝方后走（兽穴 D1，陷阱 C1、E1、D2）。"
            "行棋：每步沿上下左右走一格，不能斜走；落点须为空或可吃的对方棋子；不能吃自己的棋子，也不能走进自己的兽穴。"
            "等级：象(8) > 狮(7) > 虎(6) > 豹(5) > 狼(4) > 狗(3) > 猫(2) > 鼠(1)；等级高可吃等级低，同级不能互吃；"
            "鼠可以吃象，象不能吃鼠。河流：只有鼠能进入河流；水中的鼠不能吃岸上的棋子，岸上的棋子（含岸上的鼠）"
            "也不能吃水中的鼠；两只鼠都在水里时可以互吃。跳河：狮、虎可以沿上下或左右直线跳过整条河，落到对岸第一格；"
            "河面路径中只要有鼠（无论哪方）挡路就不能跳；落点为空或可吃的对方棋子。"
            "陷阱：踩进对方陷阱的棋子等级视为 0，可被对方任意棋子（包括鼠）吃掉，且在陷阱里吃不了任何棋子；"
            "离开对方陷阱即恢复等级；自己的棋子在己方陷阱不受影响。"
            "胜负：进入对方兽穴立即获胜；吃光对方棋子获胜；轮到某方走时该方没有任何合法走法，该方判负。"
            "本规则版本不设和棋、重复局面或步数上限。落子后伙伴会自动应手（约 0.45 秒），等待时仍可聊天。"
        )

    def opening_coordinates(self, data=None):
        if self._pvp(data):
            return "列 A–G 从左到右，行 1–9 从上到下；红方（席 0）在下方，蓝方（席 1）在上方。"
        return "列 A–G 从左到右，行 1–9 从上到下；红方（你）在下方，蓝方（伙伴）在上方。"

    # ------------------------------------------------------------------- geometry
    @staticmethod
    def effective_rank(piece, row, col):
        """Rank used for captures: 0 while standing in the opponent's trap."""
        if not piece:
            return 0
        owner = TRAP_OWNER[row][col]
        if owner is not None and owner != piece["side"]:
            return 0
        return RANK[piece["kind"]]

    def debuffed(self, piece, row, col):
        owner = TRAP_OWNER[row][col]
        return bool(piece) and owner is not None and owner != piece["side"]

    def can_capture(self, board, fr, fc, tr, tc):
        """Whether the piece on (fr, fc) may capture the enemy piece on (tr, tc)."""
        piece = board[fr][fc]
        target = board[tr][tc]
        if piece is None or target is None or piece["side"] == target["side"]:
            return False
        # Water targets: only a rat already in the water may eat a rat in the water.
        if WATER[tr][tc]:
            return piece["kind"] == "rat" and target["kind"] == "rat" and WATER[fr][fc]
        # A rat in the water cannot prey on the bank.
        if WATER[fr][fc]:
            return False
        attacker = self.effective_rank(piece, fr, fc)
        defender = self.effective_rank(target, tr, tc)
        if attacker == 0:
            return False
        if defender == 0:
            return True  # any piece of rank >= 1 may take a piece stuck in its trap
        if attacker == defender:
            return False
        if piece["kind"] == "elephant" and target["kind"] == "rat":
            return False
        if piece["kind"] == "rat" and target["kind"] == "elephant":
            return True
        return attacker > defender

    def generate_moves(self, board, side):
        """Every legal move for ``side`` as ``(from_row, from_col, to_row, to_col)``."""
        if side not in SIDES:
            return []
        moves = []
        own_den = DEN[side]
        for r in range(ROWS):
            row = board[r]
            for c in range(COLS):
                piece = row[c]
                if piece is None or piece["side"] != side:
                    continue
                kind = piece["kind"]
                if WATER[r][c] and kind != "rat":
                    continue  # defensive: only rats can ever stand in water
                for nr, nc in NEIGHBORS[r][c]:
                    if (nr, nc) == own_den:
                        continue
                    target = board[nr][nc]
                    if target is not None:
                        if target["side"] == side or not self.can_capture(board, r, c, nr, nc):
                            continue
                    elif WATER[nr][nc] and kind != "rat":
                        continue
                    moves.append((r, c, nr, nc))
                if kind in JUMPS_KINDS:
                    for tr, tc, path in JUMPS[r][c]:
                        if (tr, tc) == own_den:
                            continue
                        if any(board[pr][pc] is not None for pr, pc in path):
                            continue
                        target = board[tr][tc]
                        if target is not None:
                            if target["side"] == side or not self.can_capture(board, r, c, tr, tc):
                                continue
                        moves.append((r, c, tr, tc))
        return moves

    # Readable aliases matching the naming used by other board games in the repo.
    legal_moves = generate_moves
    legal = generate_moves

    def moved(self, board, move):
        """Return a new board with ``move`` applied; the input board is untouched."""
        fr, fc, tr, tc = move
        result = [row[:] for row in board]
        result[tr][tc] = result[fr][fc]
        result[fr][fc] = None
        return result

    # --------------------------------------------------------------------- parsing
    @staticmethod
    def _point(value):
        if isinstance(value, (list, tuple)):
            if len(value) != 2:
                return None
            row, col = value[0], value[1]
        elif isinstance(value, dict):
            if set(value) != {"row", "col"}:
                return None
            row, col = value["row"], value["col"]
        else:
            return None
        # ``type(...) is int`` deliberately rejects booleans and floats.
        if type(row) is not int or type(col) is not int:
            return None
        if not (0 <= row < ROWS and 0 <= col < COLS):
            return None
        return row, col

    def parse_move(self, text):
        """Parse a strict move payload, returning ``(fr, fc, tr, tc)`` or ``None``.

        Accepted: a JSON string or already-decoded dict with ``from``/``to`` as
        ``[row, col]`` lists (or ``(row, col)`` tuples in Python) or
        ``{"row": r, "col": c}`` objects, plus an optional ``"action": "move"``.
        Coordinates are 0-based, must be plain ints and lie on the board.
        Coordinate strings, chess notation and any other keys are rejected.
        """
        if isinstance(text, dict):
            action = text
        elif isinstance(text, str):
            try:
                action = json.loads(text)
            except (TypeError, ValueError):
                return None
        else:
            return None
        if not isinstance(action, dict):
            return None
        keys = set(action)
        if not {"from", "to"} <= keys or not keys <= {"from", "to", "action"}:
            return None
        if "action" in action and action["action"] != "move":
            return None
        source = self._point(action["from"])
        target = self._point(action["to"])
        if source is None or target is None:
            return None
        return source[0], source[1], target[0], target[1]

    def _format_error(self):
        return '没看懂这一步。走法用 {"from":[行,列],"to":[行,列]}（0 开始）提交，或者直接点自己的棋子再点亮的落点。'

    def reject_reason(self, data, move, side=HUMAN):
        """Explain why a well-formed move is illegal for ``side`` (never mutates)."""
        pvp = self._pvp(data)
        if side not in SIDES:
            side = HUMAN
        own_label = self._side_label(side)
        board = data["board"]
        fr, fc, tr, tc = move
        piece = board[fr][fc]
        target = board[tr][tc]
        if piece is None:
            return f"起点没有棋子，先选自己的{own_label}棋子。"
        if piece["side"] != side:
            if pvp:
                return f"那是{self._side_label(piece['side'])}的棋子，现在轮到{own_label}走棋。"
            return "那是伙伴的蓝方棋子，先选自己的红方棋子。"
        if (fr, fc) == (tr, tc):
            return "起点和终点相同，棋子没有移动。"
        if target is not None and target["side"] == side:
            return "终点被自己的棋子占着，不能吃自己的棋子。"
        if (tr, tc) == DEN[side]:
            return "不能走进自己的兽穴。"
        kind = piece["kind"]
        if (tr, tc) not in NEIGHBORS[fr][fc]:
            if kind in JUMPS_KINDS:
                jump = next(((jr, jc, path) for jr, jc, path in JUMPS[fr][fc] if (jr, jc) == (tr, tc)), None)
                if jump is None:
                    if fr == tr or fc == tc:
                        return "狮、虎只能从河岸沿直线跳过整条河，落到对岸第一格，不能隔空走子。"
                    return "只能沿上下左右走一格，不能斜走；狮、虎可以跳过整条河流。"
                if any(board[pr][pc] is not None for pr, pc in jump[2]):
                    return "河中有鼠挡路，狮、虎这一手不能跳河。"
                return self._capture_reason(piece, target, fr, fc, tr, tc)
            if fr == tr or fc == tc:
                return "棋子每次只能沿上下左右走一格；只有狮、虎可以跳河。"
            return "只能沿上下左右走一格，不能斜走。"
        if target is None:
            if WATER[tr][tc] and kind != "rat":
                return "只有鼠能进入河流，其它棋子不能下水。"
            return "这一步走不到，选一个亮起的合法落点吧。"
        return self._capture_reason(piece, target, fr, fc, tr, tc)

    def _capture_reason(self, piece, target, fr, fc, tr, tc):
        if target is None:
            return "这一步走不到，选一个亮起的合法落点吧。"
        if WATER[tr][tc]:
            return "岸上的棋子不能捕食水中的鼠；只有两只鼠都在水里时才能互吃。"
        if WATER[fr][fc]:
            return "水中的鼠不能捕食岸上的棋子，先上岸再找机会吧。"
        attacker = self.effective_rank(piece, fr, fc)
        defender = self.effective_rank(target, tr, tc)
        if attacker == 0:
            return "这只棋子正踩在对方的陷阱里，等级暂时为 0，吃不了子；先离开陷阱。"
        if defender == 0:
            return "这一步不合法，选一个亮起的合法落点吧。"
        if attacker == defender:
            return "同等级的棋子不能互相吃。"
        if piece["kind"] == "elephant" and target["kind"] == "rat":
            return "象不能吃鼠；只有鼠可以吃象。"
        if attacker < defender:
            return "这只棋子等级比对方低，吃不了它。"
        return "这一步不合法，选一个亮起的合法落点吧。"

    # ----------------------------------------------------------------------- rules
    def _finish(self, data, winner, reason):
        """Record a finished game and build the closing line."""
        data["status"] = "user_won" if winner == HUMAN else "bot_won"
        data["winning_reason"] = reason
        data["next"] = OPPONENT[winner]
        if self._pvp(data):
            return self._pvp_finish_turn(data, winner, reason)
        last = data["moves"][-1] if data["moves"] else None
        label = LABEL.get(last["kind"], "") if isinstance(last, dict) else ""
        if reason == "den":
            detail = f"你的{label}踏进了我的兽穴" if winner == HUMAN else f"我的{label}踏进了你的兽穴"
        elif reason == "capture_all":
            detail = "你吃光了我的棋子" if winner == HUMAN else "我把你的棋子都吃光了"
        elif reason == "no_moves":
            detail = "轮到我时已经没有合法的走法" if winner == HUMAN else "轮到你时已经没有合法的走法"
        else:
            detail = "对局结束"
        if winner == HUMAN:
            facts = f"{detail}！这局你赢了，漂亮。点“再来一局”可以再开一盘。"
            feeling = "impressed"
        else:
            facts = f"{detail}！这局我先赢下了。点“再来一局”再战一盘？"
            feeling = "smug"
        return Turn(facts, feeling, True, data["status"], generated=True)

    def _pvp_finish_turn(self, data, winner, reason):
        """Neutral, seat-aware closing line for a two-human game."""
        names = self._seat_names(data)
        winner_name, loser_name = names[0 if winner == HUMAN else 1], names[1 if winner == HUMAN else 0]
        winner_label, loser_label = self._side_label(winner), self._side_label(OPPONENT[winner])
        last = data["moves"][-1] if data.get("moves") else None
        label = LABEL.get(last["kind"], "") if isinstance(last, dict) else ""
        if reason == "den":
            piece = f"的{label}" if label else ""
            detail = (f"{winner_name}（{winner_label}）{piece}踏进了"
                      f"{loser_name}（{loser_label}）的兽穴")
        elif reason == "capture_all":
            detail = f"{winner_name}（{winner_label}）吃光了{loser_name}（{loser_label}）的棋子"
        elif reason == "no_moves":
            detail = f"{loser_name}（{loser_label}）没有合法的走法，按规则判负"
        elif reason == "concede":
            detail = f"{loser_name}（{loser_label}）认输了，这局由{winner_name}（{winner_label}）拿下"
        else:
            detail = "对局结束"
        facts = f"{detail}！{winner_name}赢下了这一局。点“再来一局”可以再开一盘。"
        return Turn(facts, "playful", True, data["status"], generated=True)

    def place(self, data, move, side):
        """Apply a move that is already known to be legal; ``None`` continues."""
        fr, fc, tr, tc = move
        board = data["board"]
        piece = board[fr][fc]
        target = board[tr][tc]
        if piece is None or piece["side"] != side:
            raise ValueError("place() expects a legal move for the moving side")
        jump = abs(tr - fr) + abs(tc - fc) > 1
        board[tr][tc] = piece
        board[fr][fc] = None
        data["moves"].append({
            "from": [fr, fc], "to": [tr, tc], "side": side, "kind": piece["kind"],
            "captured": target["kind"] if target is not None else None, "jump": jump,
        })
        opponent = OPPONENT[side]
        if (tr, tc) == DEN[opponent]:
            return self._finish(data, side, "den")
        if not any(cell is not None and cell["side"] == opponent for row in board for cell in row):
            return self._finish(data, side, "capture_all")
        if not self.generate_moves(board, opponent):
            return self._finish(data, side, "no_moves")
        data["next"] = opponent
        return None

    def advance(self, data, text, rng):
        """Resolve one move from the side to move (or explain why it was rejected).

        Solo: only the human side may move. PvP: whichever side ``data["next"]``
        points at may move (``human`` = seat 0 red, ``ai`` = seat 1 blue).
        """
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        pvp = self._pvp(data)
        if pvp:
            side = data.get("next") if data.get("next") in SIDES else HUMAN
        else:
            if data.get("next") != HUMAN:
                return Turn("等我把这一手走完，再轮到你。", generated=True)
            side = HUMAN
        board = data["board"]
        legal = self.generate_moves(board, side)
        if not legal:
            # A side with no legal move loses; normally this is caught right
            # after the opponent's move, but handle constructed/legacy states too.
            if not any(cell is not None and cell["side"] == side for row in board for cell in row):
                return self._finish(data, OPPONENT[side], "capture_all")
            return self._finish(data, OPPONENT[side], "no_moves")
        move = self.parse_move(text)
        if move is None:
            return Turn(self._format_error(), generated=True)
        if move not in legal:
            return Turn(self.reject_reason(data, move, side), generated=True)
        result = self.place(data, move, side)
        if result is not None:
            return result
        if pvp:
            names = self._seat_names(data)
            actor = names[0 if side == HUMAN else 1]
            other = names[1 if side == HUMAN else 0]
            return Turn(
                f"{actor}（{self._side_label(side)}）走{self.record_text(data['moves'][-1])}。"
                f"轮到{other}（{self._side_label(OPPONENT[side])}）。",
                generated=True,
            )
        return Turn(f"你走{self.record_text(data['moves'][-1])}。轮到我了。", generated=True)

    # -------------------------------------------------------------------- notation
    @staticmethod
    def record_text(record):
        """Chinese description of a stored move record."""
        if not isinstance(record, dict):
            return "走了一步棋"
        source, target = record.get("from"), record.get("to")
        try:
            text = f"{LABEL.get(record.get('kind'), '棋子')}从 {coord(source[0], source[1])} 到 {coord(target[0], target[1])}"
        except (TypeError, IndexError, KeyError):
            return "走了一步棋"
        extras = []
        if record.get("captured"):
            extras.append(f"吃掉{LABEL.get(record['captured'], record['captured'])}")
        if record.get("jump"):
            extras.append("跳过河流")
        if extras:
            text += "（" + "，".join(extras) + "）"
        return text

    def move_phrase(self, board, move):
        """Chinese description of a candidate move without applying it."""
        fr, fc, tr, tc = move
        piece = board[fr][fc]
        target = board[tr][tc]
        record = {
            "from": [fr, fc], "to": [tr, tc],
            "kind": piece["kind"] if piece else "",
            "captured": target["kind"] if target is not None and piece is not None and target["side"] != piece["side"] else None,
            "jump": abs(tr - fr) + abs(tc - fc) > 1,
        }
        return self.record_text(record)

    def describe_action(self, data, text):
        """Human-readable chat line for the move payload; never mutates."""
        move = self.parse_move(text)
        if move is None:
            return "我选了一步棋。"
        board = data.get("board") if isinstance(data, dict) else None
        if not isinstance(board, list) or len(board) != ROWS:
            return "我选了一步棋。"
        fr, fc, tr, tc = move
        try:
            piece = board[fr][fc]
            target = board[tr][tc]
        except (IndexError, TypeError):
            return "我选了一步棋。"
        a, b = coord(fr, fc), coord(tr, tc)
        if not isinstance(piece, dict):
            side = HUMAN
            if self._pvp(data) and data.get("next") in SIDES:
                side = data["next"]
            return f"{self._side_label(side)}想把棋子从 {a} 走到 {b}。"
        side_label = "红方" if piece.get("side") == HUMAN else "蓝方"
        label = LABEL.get(piece.get("kind"), "棋子")
        phrase = f"{side_label}{label}从 {a} 到 {b}"
        if isinstance(target, dict):
            if target.get("side") != piece.get("side"):
                phrase += f"，打算吃{LABEL.get(target.get('kind'), '子')}"
            else:
                phrase += f"，但那里有自己的{LABEL.get(target.get('kind'), '棋子')}"
        if abs(fr - tr) + abs(fc - tc) > 1:
            phrase += "，走的是跳河路线"
        return phrase + "。"

    # ------------------------------------------------------------------ projection
    @staticmethod
    def _public_move(record, with_text=False):
        source, target = record["from"], record["to"]
        item = {
            "from": [source[0], source[1]],
            "to": [target[0], target[1]],
            "side": record["side"],
            "kind": record["kind"],
            "captured": record.get("captured"),
            "jump": bool(record.get("jump")),
        }
        if with_text:
            item["text"] = JungleChessGame.record_text(record)
        return item

    def in_trap(self, board):
        """Pieces currently standing in the opponent's trap (rank treated as 0)."""
        result = []
        for r in range(ROWS):
            for c in range(COLS):
                piece = board[r][c]
                if piece is not None and self.debuffed(piece, r, c):
                    result.append({"at": [r, c], "side": piece["side"], "kind": piece["kind"]})
        return result

    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe fields; every value is copied."""
        board = data["board"]
        status = data["status"]
        pvp = self._pvp(data)
        next_turn = data["next"] if data["next"] in SIDES else HUMAN
        moves = data["moves"]
        legal = []
        if status == "playing" and (pvp or next_turn == HUMAN):
            # Solo only advertises the human's moves; PvP advertises the moves
            # of whichever seat is to move so both clients can highlight them.
            legal_side = next_turn if pvp else HUMAN
            for fr, fc, tr, tc in self.generate_moves(board, legal_side):
                legal.append({
                    "from": [fr, fc], "to": [tr, tc],
                    "jump": abs(tr - fr) + abs(tc - fc) > 1,
                    "capture": board[tr][tc] is not None,
                })
        counts = {HUMAN: 0, AI: 0}
        cells = []
        for row in board:
            out = []
            for piece in row:
                if piece is None:
                    out.append(None)
                else:
                    counts[piece["side"]] += 1
                    out.append({"side": piece["side"], "kind": piece["kind"]})
            cells.append(out)
        recent = [self._public_move(record, with_text=True) for record in moves[-6:]]
        view = {
            "rules_version": RULES_VERSION,
            "board": cells,
            "next": next_turn,
            "move_count": len(moves),
            "last_move": self._public_move(moves[-1]) if moves else None,
            "history": recent,
            "status": status,
            "legal_moves": legal,
            "in_trap": self.in_trap(board),
            "winning_reason": data.get("winning_reason", ""),
            "piece_counts": counts,
            "rules": self.instructions(data),
            "coordinates": self.opening_coordinates(data),
        }
        if pvp:
            view["pvp"] = True
            view["seat_names"] = self._seat_names(data)
        return view

    def scene_details(self, view):
        """Derive committed facts for conversation strictly from a public view."""
        if not isinstance(view, dict) or not view:
            return None
        status = view.get("status")
        if not isinstance(status, str) or status not in {"playing", "user_won", "bot_won", "draw", "stopped"}:
            status = "playing"
        next_turn = view.get("next") if _member(view.get("next"), SIDES) else HUMAN
        move_count = view.get("move_count")
        if type(move_count) is not int or move_count < 0:
            move_count = 0
        reason = view.get("winning_reason")
        if not isinstance(reason, str):
            reason = ""
        reason_text = {"den": "踏入对方兽穴", "capture_all": "吃光对方棋子", "no_moves": "对方无合法走法", "concede": "主动结束本局"}.get(reason, "")

        counts = {HUMAN: 0, AI: 0}
        traps = []
        raw_board = view.get("board")
        if isinstance(raw_board, list):
            for r, row in enumerate(raw_board[:ROWS]):
                if not isinstance(row, list):
                    continue
                for c, piece in enumerate(row[:COLS]):
                    if not isinstance(piece, dict):
                        continue
                    side, kind = piece.get("side"), piece.get("kind")
                    if not _member(side, SIDES) or not _member(kind, RANK):
                        continue
                    counts[side] += 1
                    owner = TRAP_OWNER[r][c]
                    if owner is not None and owner != side:
                        traps.append({"at": coord(r, c), "side": side, "kind": kind,
                                      "label": LABEL[kind], "effective_rank": 0})
        raw_counts = view.get("piece_counts")
        if isinstance(raw_counts, dict):
            for side in SIDES:
                value = raw_counts.get(side)
                if type(value) is int and value >= 0:
                    counts[side] = value

        recent = []
        raw_history = view.get("history")
        if isinstance(raw_history, list):
            for item in raw_history[-6:]:
                if not isinstance(item, dict):
                    continue
                source, target = item.get("from"), item.get("to")
                if not (isinstance(source, list) and isinstance(target, list) and len(source) == 2 and len(target) == 2):
                    continue
                if any(type(v) is not int for v in source + target):
                    continue
                if not (0 <= source[0] < ROWS and 0 <= source[1] < COLS and 0 <= target[0] < ROWS and 0 <= target[1] < COLS):
                    continue
                side = item.get("side") if _member(item.get("side"), SIDES) else HUMAN
                kind = item.get("kind") if _member(item.get("kind"), RANK) else ""
                captured = item.get("captured") if _member(item.get("captured"), RANK) else ""
                actor = side
                piece_label = LABEL.get(kind, "棋子")
                text = f"{piece_label}从 {coord(source[0], source[1])} 到 {coord(target[0], target[1])}"
                if captured:
                    text += f"，吃掉{LABEL[captured]}"
                if item.get("jump"):
                    text += "，跳河"
                recent.append({
                    "actor": actor, "side": side, "piece": piece_label, "kind": kind,
                    "from": [source[0], source[1]], "to": [target[0], target[1]],
                    "from_label": coord(source[0], source[1]), "to_label": coord(target[0], target[1]),
                    "captured": LABEL[captured] if captured else "", "jump": bool(item.get("jump")),
                    "text": text,
                })

        last = None
        raw_last = view.get("last_move")
        if isinstance(raw_last, dict):
            source, target = raw_last.get("from"), raw_last.get("to")
            if (isinstance(source, list) and isinstance(target, list) and len(source) == 2 and len(target) == 2
                    and all(type(v) is int for v in source + target)
                    and 0 <= source[0] < ROWS and 0 <= source[1] < COLS and 0 <= target[0] < ROWS and 0 <= target[1] < COLS):
                side = raw_last.get("side") if _member(raw_last.get("side"), SIDES) else HUMAN
                kind = raw_last.get("kind") if _member(raw_last.get("kind"), RANK) else ""
                captured = raw_last.get("captured") if _member(raw_last.get("captured"), RANK) else ""
                piece_label = LABEL.get(kind, "棋子")
                text = f"{piece_label}从 {coord(source[0], source[1])} 到 {coord(target[0], target[1])}"
                if captured:
                    text += f"，吃掉{LABEL[captured]}"
                if raw_last.get("jump"):
                    text += "，跳河"
                last = {
                    "actor": side, "side": side, "piece": piece_label, "kind": kind,
                    "from": [source[0], source[1]], "to": [target[0], target[1]],
                    "from_label": coord(source[0], source[1]), "to_label": coord(target[0], target[1]),
                    "captured": LABEL[captured] if captured else "", "jump": bool(raw_last.get("jump")),
                    "text": text,
                }
        if last is None and recent:
            last = dict(recent[-1])

        pvp = bool(view.get("pvp"))
        names = self._seat_names(view) if pvp else None
        if pvp:
            red_name, blue_name = names
            if status == "user_won":
                summary = f"斗兽棋（双人）：共 {move_count} 手，{red_name}（红方）获胜"
            elif status == "bot_won":
                summary = f"斗兽棋（双人）：共 {move_count} 手，{blue_name}（蓝方）获胜"
            elif status == "draw":
                summary = f"斗兽棋（双人）：共 {move_count} 手，双方和棋"
            elif status == "stopped":
                summary = f"斗兽棋（双人）：共 {move_count} 手，对局已结束，未分胜负"
            else:
                turn_text = f"{red_name}（红方）" if next_turn == HUMAN else f"{blue_name}（蓝方）"
                summary = f"斗兽棋（双人）：共 {move_count} 手，轮到{turn_text}走棋，尚未分胜负"
        else:
            if status == "user_won":
                summary = f"斗兽棋：共 {move_count} 手，用户（红方）获胜"
            elif status == "bot_won":
                summary = f"斗兽棋：共 {move_count} 手，AI伙伴（蓝方）获胜"
            elif status == "draw":
                summary = f"斗兽棋：共 {move_count} 手，双方和棋"
            elif status == "stopped":
                summary = f"斗兽棋：共 {move_count} 手，用户结束了这局，未分胜负"
            else:
                turn_text = "用户（红方）" if next_turn == HUMAN else "AI伙伴（蓝方）"
                summary = f"斗兽棋：共 {move_count} 手，轮到{turn_text}走棋，尚未分胜负"
        if reason_text and status in {"user_won", "bot_won"}:
            summary += f"（{reason_text}）"
        summary += "。"
        summary += f"盘面棋子：红方 {counts[HUMAN]} 枚、蓝方 {counts[AI]} 枚。"
        if last is not None:
            summary += f"最近一手：{last['text']}。"
        if traps:
            summary += "陷阱中：" + "、".join(f"{item['label']}（{item['side']}，{item['at']}）" for item in traps) + "。"
        details = {
            "summary": summary,
            "move_count": move_count,
            "next": next_turn,
            "status": status,
            "winning_reason": reason,
            "piece_counts": counts,
            "recent_moves": recent,
            "in_trap": traps,
            "rank_info": "等级从高到低：象(8) > 狮(7) > 虎(6) > 豹(5) > 狼(4) > 狗(3) > 猫(2) > 鼠(1)；鼠可吃象，象不能吃鼠，同级不能互吃；鼠可入水，狮虎可跳河，踩进对方陷阱的棋子等级为 0。",
        }
        if last is not None:
            details["last_move"] = last
        if pvp:
            details["pvp"] = True
            details["seat_names"] = list(names)
        return details

    # -------------------------------------------------------------------------- AI
    def evaluate(self, board, side):
        """Static evaluation in centipawn-like integer units, from ``side``'s view."""
        if side not in SIDES:
            return 0
        total = 0
        for r in range(ROWS):
            row = board[r]
            for c in range(COLS):
                piece = row[c]
                if piece is None:
                    continue
                owner = piece["side"]
                value = VALUE[piece["kind"]]
                trap_owner = TRAP_OWNER[r][c]
                if trap_owner is not None and trap_owner != owner:
                    value = value * 3 // 10  # stuck in the enemy trap: vulnerable
                goal = DEN[OPPONENT[owner]]
                dist = abs(goal[0] - r) + abs(goal[1] - c)
                value += (10 - dist) * 3
                if dist == 1:
                    value += 24
                if WATER[r][c]:
                    value += 8
                total += value if owner == side else -value
        return total

    def _move_order_score(self, board, move):
        fr, fc, tr, tc = move
        piece = board[fr][fc]
        target = board[tr][tc]
        side = piece["side"] if piece is not None else HUMAN
        goal = DEN[OPPONENT[side]]
        score = 0
        if (tr, tc) == goal:
            return 10_000_000
        if target is not None:
            score += 10_000 + VALUE[target["kind"]] * 10 - VALUE[piece["kind"]]
            trap_owner = TRAP_OWNER[tr][tc]
            if trap_owner is not None and trap_owner != target["side"]:
                score += 600
        if abs(tr - fr) + abs(tc - fc) > 1:
            score += 60
        score += (abs(fr - goal[0]) + abs(fc - goal[1]) - abs(tr - goal[0]) - abs(tc - goal[1])) * 8
        trap_owner = TRAP_OWNER[tr][tc]
        if trap_owner is not None and trap_owner != side:
            score -= 25
        return score

    def ordered(self, board, moves):
        return sorted(moves, key=lambda move: self._move_order_score(board, move), reverse=True)

    def best_move(self, board, side=AI, max_depth=None, node_limit=None, time_limit=None):
        """Pick a move locally with iterative-deepening alpha-beta.

        Returns ``(move, score, nodes)`` where ``move`` is a legal tuple (or
        ``None`` when the side has no legal move), ``score`` is from ``side``'s
        view and ``nodes`` never exceeds ``node_limit``.  The search is
        deterministic: no randomness, no clock unless ``time_limit`` is given.
        """
        if side not in SIDES:
            raise ValueError("side must be 'human' or 'ai'")
        limit = self.NODE_LIMIT if node_limit is None else max(1, int(node_limit))
        depth_limit = self.SEARCH_DEPTH if max_depth is None else max(0, int(max_depth))
        qdepth_limit = self.QUIESCENCE_DEPTH
        deadline = None
        if time_limit is not None:
            deadline = time.monotonic() + max(0.0, float(time_limit))

        root_moves = self.generate_moves(board, side)
        if not root_moves:
            return None, 0, 0
        enemy_den = DEN[OPPONENT[side]]
        # Immediate den entry always wins: take it without spending search nodes.
        for move in root_moves:
            if (move[2], move[3]) == enemy_den:
                return move, WIN_SCORE, 0

        state = {"nodes": 0}

        def tick():
            used = state["nodes"]
            if used >= limit:
                raise _SearchAbort
            state["nodes"] = used + 1
            if deadline is not None and (state["nodes"] & 31) == 0:
                if time.monotonic() > deadline:
                    raise _SearchAbort

        def quiescence(b, s, alpha, beta, ply, qdepth, moves=None):
            tick()
            stand = self.evaluate(b, s)
            if qdepth <= 0:
                return stand
            if stand >= beta:
                return stand
            if stand > alpha:
                alpha = stand
            if moves is None:
                moves = self.generate_moves(b, s)
                if not moves:
                    return -WIN_SCORE + ply
            target_den = DEN[OPPONENT[s]]
            captures = [m for m in moves if b[m[2]][m[3]] is not None or (m[2], m[3]) == target_den]
            if not captures:
                return stand
            captures.sort(key=lambda m: self._move_order_score(b, m), reverse=True)
            for m in captures:
                if (m[2], m[3]) == target_den:
                    return WIN_SCORE - ply
                child = self.moved(b, m)
                score = -quiescence(child, OPPONENT[s], -beta, -alpha, ply + 1, qdepth - 1)
                if score > stand:
                    stand = score
                if stand > alpha:
                    alpha = stand
                if alpha >= beta:
                    break
            return stand

        def negamax(b, s, depth, alpha, beta, ply):
            tick()
            moves = self.generate_moves(b, s)
            if not moves:
                return -WIN_SCORE + ply
            if depth <= 0:
                return quiescence(b, s, alpha, beta, ply, qdepth_limit, moves)
            moves = self.ordered(b, moves)
            best = -WIN_SCORE * 2
            target_den = DEN[OPPONENT[s]]
            for m in moves:
                if (m[2], m[3]) == target_den:
                    score = WIN_SCORE - ply
                else:
                    child = self.moved(b, m)
                    score = -negamax(child, OPPONENT[s], depth - 1, -beta, -alpha, ply + 1)
                if score > best:
                    best = score
                if best > alpha:
                    alpha = best
                if alpha >= beta:
                    break
            return best

        ordered_root = self.ordered(board, root_moves)
        best_move = ordered_root[0]
        best_score = -WIN_SCORE * 2
        if depth_limit <= 0:
            return best_move, self.evaluate(board, side), 0

        for depth in range(1, depth_limit + 1):
            try:
                alpha = -WIN_SCORE * 2
                local_best, local_score = None, -WIN_SCORE * 2
                for move in ordered_root:
                    if (move[2], move[3]) == enemy_den:
                        local_best, local_score = move, WIN_SCORE
                        break
                    child = self.moved(board, move)
                    score = -negamax(child, OPPONENT[side], depth - 1, -WIN_SCORE * 2, -alpha, 1)
                    if score > local_score:
                        local_best, local_score = move, score
                    if score > alpha:
                        alpha = score
                best_move, best_score = local_best, local_score
                # Search the previous best first at the next iteration.
                ordered_root.remove(best_move)
                ordered_root.insert(0, best_move)
                if best_score >= WIN_SCORE - 1000:
                    break
            except _SearchAbort:
                break
        return best_move, best_score, min(state["nodes"], limit)

    # ---------------------------------------------------------------------- turns
    def ai_delay(self, data):
        if self._pvp(data):
            return None
        if data.get("status", "playing") != "playing":
            return None
        return self.AI_DELAY if data.get("next") == AI else None

    async def ai_turn(self, data, rng, speak):
        """Play one local move for the companion; no language model is involved."""
        if self._pvp(data):
            if data.get("status", "playing") != "playing":
                return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
            return Turn("双人对战中由两位玩家轮流落子，本地 AI 不会代走。", generated=True)
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        if data.get("next") != AI:
            return Turn("轮到你了，点自己的棋子再点亮起的落点吧。", generated=True)
        board = data["board"]
        legal = self.generate_moves(board, AI)
        if not legal:
            if not any(cell is not None and cell["side"] == AI for row in board for cell in row):
                return self._finish(data, HUMAN, "capture_all")
            return self._finish(data, HUMAN, "no_moves")
        move, _score, _nodes = await asyncio.to_thread(self.best_move, board, AI)
        if move is None or move not in legal:  # local search must only return legal moves
            move = legal[0]
        result = self.place(data, move, AI)
        if result is not None:
            return result
        return Turn(f"我走{self.record_text(data['moves'][-1])}。轮到你了。", generated=True)

    def hint(self, data):
        """Suggest one legal local-search move for the side to move; never mutates."""
        if data.get("status", "playing") != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        pvp = self._pvp(data)
        if pvp:
            side = data.get("next") if data.get("next") in SIDES else HUMAN
        elif data.get("next") != HUMAN:
            return Turn("等我把这一手走完，再给你建议。", generated=True)
        else:
            side = HUMAN
        board = data["board"]
        legal = self.generate_moves(board, side)
        if not legal:
            if pvp:
                return Turn("当前这一方没有合法的走法了。", generated=True)
            return Turn("你现在没有合法的走法了。", generated=True)
        move, _score, _nodes = self.best_move(board, side, max_depth=self.HINT_DEPTH, node_limit=self.HINT_NODES)
        if move is None or move not in legal:
            move = legal[0]
        if pvp:
            actor = self._seat_name(data, side)
            return Turn(
                f"轮到{actor}（{self._side_label(side)}），可以试试：{self.move_phrase(board, move)}。"
                "这是本地搜索给当前一方的一步建议，不代表必胜，落子前也可以再想想。",
                generated=True,
            )
        return Turn(
            f"可以试试：{self.move_phrase(board, move)}。这是本地搜索给的一步建议，不代表必胜，落子前也可以再想想。",
            generated=True,
        )

    def concede(self, data):
        """Solo: end as ``stopped``. PvP: the side to move forfeits, the other wins."""
        if data.get("status", "playing") != "playing":
            outcome = data.get("status") if data.get("status") in {"user_won", "bot_won", "draw", "stopped"} else "stopped"
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", True, outcome, generated=True)
        if self._pvp(data):
            side = data.get("next") if data.get("next") in SIDES else HUMAN
            return self._finish(data, OPPONENT[side], "concede")
        data["status"] = "stopped"
        data["winning_reason"] = "concede"
        moves = len(data.get("moves", []))
        tail = (f"已经走了 {moves} 手。" if moves else "棋盘还没动过。")
        return Turn("好，这一局就先收在这里。" + tail + "想再玩时点“再来一局”，我们重新摆一盘。",
                    "relaxed", True, "stopped", generated=True)
