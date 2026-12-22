"""Server-side rules for the 2048-style tile merging puzzle.

The browser renderer only draws the public projection and submits one of the
four slide directions (or an undo request).  Every rule, including spawning,
scoring, undo history, endings and the best score, is decided here.
"""

import copy
import json

from .game_api import PUZZLE_GAMES, Game, Turn

SIZE = 4
TARGET = 2048
SPAWN_FOUR_CHANCE = 0.1
UNDO_LIMIT = 5

DIRECTIONS = ("up", "left", "down", "right")
DIRECTION_LABELS = {"up": "向上", "down": "向下", "left": "向左", "right": "向右"}

_DIRECTION_ALIASES = {
    "up": "up", "w": "up", "arrowup": "up", "↑": "up", "上": "up", "向上": "up",
    "向上滑": "up", "上滑": "up", "往上": "up", "向上滑动": "up",
    "down": "down", "s": "down", "arrowdown": "down", "↓": "down", "下": "down", "向下": "down",
    "向下滑": "down", "下滑": "down", "往下": "down", "向下滑动": "down",
    "left": "left", "a": "left", "arrowleft": "left", "←": "left", "左": "left", "向左": "left",
    "向左滑": "left", "左滑": "left", "往左": "left", "向左滑动": "left",
    "right": "right", "d": "right", "arrowright": "right", "→": "right", "右": "right", "向右": "right",
    "向右滑": "right", "右滑": "right", "往右": "right", "向右滑动": "right",
}
_UNDO_ALIASES = {"undo", "u", "撤销", "悔棋", "撤回", "撤销上一步", "撤回上一步", "回退", "退回上一步"}


def _parse_direction(value):
    """Return a canonical direction for a string, or ``""``."""
    if not isinstance(value, str):
        return ""
    return _DIRECTION_ALIASES.get(value.strip().lower(), "")


def _action_from_mapping(value):
    """Resolve a JSON-like mapping to ``("move", direction)`` or ``("undo", "")``."""
    if value.get("undo") is True:
        return "undo", ""
    for key in ("direction", "dir", "move", "action", "type", "op", "operation", "key", "code", "input"):
        if key not in value:
            continue
        candidate = value[key]
        if isinstance(candidate, dict):
            kind, direction = _action_from_mapping(candidate)
            if kind:
                return kind, direction
        elif isinstance(candidate, str):
            direction = _parse_direction(candidate)
            if direction:
                return "move", direction
            if candidate.strip().lower() in _UNDO_ALIASES:
                return "undo", ""
    return "", ""


def _parse_action(text):
    """Tolerantly resolve plain strings, JSON strings and already-decoded mappings."""
    if isinstance(text, dict):
        return _action_from_mapping(text)
    if not isinstance(text, str):
        return "", ""
    raw = text.strip()
    if not raw:
        return "", ""
    direction = _parse_direction(raw)
    if direction:
        return "move", direction
    if raw.lower() in _UNDO_ALIASES:
        return "undo", ""
    try:
        decoded = json.loads(raw)
    except (ValueError, TypeError):
        return "", ""
    if isinstance(decoded, str):
        return _parse_action(decoded)
    if isinstance(decoded, dict):
        return _action_from_mapping(decoded)
    return "", ""


class Merge2048Game(Game):
    """4×4 2048: slide, merge each tile at most once, reach 2048."""

    name = "2048 方阵"
    short_name = "2048"
    aliases = ("2048", "数字合并", "合并方阵", "2048方阵", "数字方阵", "merge2048", "merge 2048")
    description = "上下左右滑动方阵，把相同数字合并成 2048。每滑一次，都会冒出一个新方块。"
    icon = "⊞"
    category = PUZZLE_GAMES
    duration = "3–8 分钟"
    web_script = "games/merge2048.js"
    player_roles = {"human": "用户玩家，负责滑动 2048 方阵", "ai": "你，AI伙伴，陪玩、支招和聊天"}
    quick_messages = (
        ("下一步怎么走？", "现在这个 2048 方阵往哪边滑比较好？先跟我聊聊思路，不用替我走。"),
        ("夸夸这一手", "看看我刚滑的这一步，你觉得怎么样？"),
        ("局面有点挤", "方阵有点挤了，你觉得我该先保住哪一块？"),
        ("离 2048 还远吗？", "现在离 2048 还差多少？陪我聊聊接下来的节奏吧。"),
    )

    target = TARGET
    undo_limit = UNDO_LIMIT
    spawn_four_chance = SPAWN_FOUR_CHANCE

    # ------------------------------------------------------------------ setup
    def start(self, config, rng):
        data = self._new_data()
        self._spawn(data, rng)
        self._spawn(data, rng)
        return data

    def restart(self, config, rng, previous_view):
        """Start a fresh board while keeping only the recorded best score."""
        best = 0
        if isinstance(previous_view, dict):
            value = previous_view.get("best_score")
            if type(value) is int and value > 0:
                best = min(value, 10**12)
        data = self._new_data(best)
        self._spawn(data, rng)
        self._spawn(data, rng)
        return data

    def _new_data(self, best_score=0):
        return {"board": [[0] * SIZE for _ in range(SIZE)], "score": 0, "moves": 0,
                "target": self.target, "best_score": best_score, "over": "", "history": [],
                "last_move": None, "undo_limit": self.undo_limit}

    # ------------------------------------------------------------------ inputs
    def advance(self, data, text, rng):
        kind, direction = _parse_action(text)
        if not kind:
            return Turn("没认出这一步操作。用方向键、WASD 或屏幕上的方向按钮滑动方阵就好。", generated=True)
        if not isinstance(data, dict) or not self._valid_board(data.get("board")):
            return Turn("方阵状态还没准备好，点「再来一局」重新摆一个吧。", generated=True)
        over = data.get("over", "")
        if over:
            if over == "stopped":
                return Turn("这一局已经收起来了，点「再来一局」重新摆一个方阵吧。", generated=True)
            return Turn("这一局已经结束了，点「再来一局」重新开始吧。", generated=True)
        if kind == "undo":
            return self._undo(data)
        return self._move(data, direction, rng)

    def _move(self, data, direction, rng):
        board = data["board"]
        next_board, gained, merges = self._slide(board, direction)
        if next_board == board:
            return Turn(f"{DIRECTION_LABELS[direction]}滑不动，换一个方向试试。", generated=True)

        history = data.get("history")
        if not isinstance(history, list):
            history = []
            data["history"] = history
        limit = self._undo_limit(data)
        if limit > 0:
            history.append({"board": [row[:] for row in board],
                            "score": self._number(data.get("score"), 0),
                            "moves": self._number(data.get("moves"), 0)})
            if len(history) > limit:
                del history[:-limit]
        else:
            history.clear()

        data["board"] = next_board
        data["score"] = self._number(data.get("score"), 0) + gained
        data["moves"] = self._number(data.get("moves"), 0) + 1
        if data["score"] > self._number(data.get("best_score"), 0):
            data["best_score"] = data["score"]
        spawned = self._spawn(data, rng)
        data["last_move"] = {"action": "move", "direction": direction, "gained": gained,
                             "spawned": spawned, "merges": merges}

        target = self._number(data.get("target"), self.target)
        if target < 2:
            target = self.target
        max_tile = self._max_tile(data["board"])
        score, moves = data["score"], data["moves"]
        if max_tile >= target:
            data["over"] = "won"
            return Turn(f"合出了 {target}！方阵达成目标，这局你赢了：{score} 分、{moves} 步，最大块 {max_tile}。",
                        "impressed", finished=True, outcome="puzzle_win", generated=True)
        if not self._legal(data["board"]):
            data["over"] = "lost"
            return Turn(f"没有可移动的方向了。这局走到 {score} 分、最大块 {max_tile}，共 {moves} 步，收在这里。",
                        "relaxed", finished=True, outcome="puzzle_over", generated=True)

        fact = f"{DIRECTION_LABELS[direction]}滑动"
        if gained:
            fact += f"，合并得 {gained} 分"
        if spawned:
            fact += f"，新的 {spawned['value']} 出现在第 {spawned['row'] + 1} 行第 {spawned['col'] + 1} 列"
        fact += f"。现在 {score} 分，最大块 {max_tile}。"
        return Turn(fact, "playful", generated=True)

    def _undo(self, data):
        history = data.get("history")
        if not isinstance(history, list) or not history:
            return Turn("现在还没有可以撤销的步骤。", generated=True)
        snapshot = history.pop()
        if not isinstance(snapshot, dict) or not self._valid_board(snapshot.get("board")):
            history.clear()
            return Turn("上一步的记录不完整，先继续滑动吧。", generated=True)
        data["board"] = [row[:] for row in snapshot["board"]]
        data["score"] = max(0, self._number(snapshot.get("score"), 0))
        data["moves"] = max(0, self._number(snapshot.get("moves"), 0))
        data["best_score"] = max(self._number(data.get("best_score"), 0), data["score"])
        data["over"] = ""
        data["last_move"] = {"action": "undo", "direction": "", "gained": 0, "spawned": None, "merges": []}
        return Turn("已撤销上一步，棋盘和分数恢复到了滑动前；最高分记录保留。", "playful", generated=True)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _merge_line(line):
        """Merge one line towards its end. Returns (result, gained, merged indexes)."""
        values = [value for value in line if value]
        output = []
        gained = 0
        merged_at = []
        cursor = 0
        index = 0
        while cursor < len(values):
            value = values[cursor]
            if cursor + 1 < len(values) and values[cursor + 1] == value:
                total = value * 2
                output.append(total)
                gained += total
                merged_at.append(index)
                cursor += 2
            else:
                output.append(value)
                cursor += 1
            index += 1
        output.extend([0] * (SIZE - len(output)))
        return output, gained, merged_at

    @classmethod
    def _slide(cls, board, direction):
        """Return (next_board, gained, merges) without mutating *board*."""
        result = [[0] * SIZE for _ in range(SIZE)]
        gained = 0
        merges = []
        if direction in ("left", "right"):
            for row in range(SIZE):
                line = board[row][:] if direction == "left" else board[row][::-1]
                merged, gain, merged_at = cls._merge_line(line)
                gained += gain
                if direction == "right":
                    merged.reverse()
                result[row] = merged
                for index in merged_at:
                    col = index if direction == "left" else SIZE - 1 - index
                    merges.append({"row": row, "col": col, "value": merged[col]})
        else:
            for col in range(SIZE):
                line = [board[row][col] for row in range(SIZE)]
                if direction == "down":
                    line.reverse()
                merged, gain, merged_at = cls._merge_line(line)
                gained += gain
                if direction == "down":
                    merged.reverse()
                for row in range(SIZE):
                    result[row][col] = merged[row]
                for index in merged_at:
                    row = index if direction == "up" else SIZE - 1 - index
                    merges.append({"row": row, "col": col, "value": result[row][col]})
        merges.sort(key=lambda item: (item["row"], item["col"]))
        return result, gained, merges

    @classmethod
    def _legal(cls, board):
        return [direction for direction in DIRECTIONS if cls._slide(board, direction)[0] != board]

    @classmethod
    def _spawn_value(cls, rng):
        roll = getattr(rng, "random", None)
        if callable(roll):
            try:
                return 4 if float(roll()) < cls.spawn_four_chance else 2
            except (TypeError, ValueError, OverflowError):
                pass
        choose = getattr(rng, "choice", None)
        if callable(choose):
            try:
                return 4 if choose((2,) * 9 + (4,)) == 4 else 2
            except (AttributeError, TypeError, ValueError, IndexError):
                pass
        return 2

    @staticmethod
    def _pick_empty(empty, rng):
        try:
            index = rng.randrange(len(empty))
            if type(index) is int and 0 <= index < len(empty):
                return empty[index]
        except (AttributeError, TypeError, ValueError):
            pass
        try:
            picked = rng.choice(empty)
            if type(picked) is int and 0 <= picked < len(empty):
                return empty[picked]
            if isinstance(picked, (list, tuple)) and len(picked) == 2:
                pair = (picked[0], picked[1])
                if pair in empty:
                    return pair
        except (AttributeError, TypeError, ValueError, IndexError):
            pass
        return empty[0]

    def _spawn(self, data, rng):
        board = data["board"]
        empty = [(row, col) for row in range(SIZE) for col in range(SIZE) if not board[row][col]]
        if not empty:
            return None
        value = self._spawn_value(rng)
        row, col = self._pick_empty(empty, rng)
        board[row][col] = value
        return {"row": row, "col": col, "value": value}

    @staticmethod
    def _max_tile(board):
        return max((value for row in board for value in row if type(value) is int), default=0)

    @staticmethod
    def _valid_board(board):
        return (isinstance(board, list) and len(board) == SIZE
                and all(isinstance(row, list) and len(row) == SIZE
                        and all(type(value) is int and value >= 0 for value in row) for row in board))

    @classmethod
    def _copy_board(cls, board):
        return [row[:] for row in board] if cls._valid_board(board) else [[0] * SIZE for _ in range(SIZE)]

    @staticmethod
    def _number(value, default=0):
        if type(value) is int:
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return default

    @classmethod
    def _undo_limit(cls, data):
        value = data.get("undo_limit") if isinstance(data, dict) else None
        if type(value) is int and 0 <= value <= 20:
            return value
        return cls.undo_limit

    # ------------------------------------------------------------------ hints
    @staticmethod
    def _board_value(board, gained, target, safe):
        max_tile = max(max(row) for row in board)
        if max_tile >= target:
            return 1_000_000.0
        score = gained * 1.1
        empties = sum(1 for row in board for value in row if not value)
        score += empties * 24.0
        corners = (board[0][0], board[0][3], board[3][0], board[3][3])
        edges = (board[0][1], board[0][2], board[1][0], board[2][0],
                 board[1][3], board[2][3], board[3][1], board[3][2])
        if max_tile in corners:
            score += 34.0
        elif max_tile in edges:
            score += 12.0
        smoothness = 0.0
        for row in range(SIZE):
            for col in range(SIZE):
                value = board[row][col]
                if not value:
                    continue
                if col + 1 < SIZE and board[row][col + 1]:
                    smoothness += abs(value - board[row][col + 1])
                if row + 1 < SIZE and board[row + 1][col]:
                    smoothness += abs(value - board[row + 1][col])
        score -= smoothness * 0.18

        def drift(values):
            rising = sum(max(0, values[index] - values[index + 1]) for index in range(SIZE - 1))
            falling = sum(max(0, values[index + 1] - values[index]) for index in range(SIZE - 1))
            return min(rising, falling)

        score -= sum(drift(board[row]) for row in range(SIZE)) * 0.06
        score -= sum(drift([board[row][col] for row in range(SIZE)]) for col in range(SIZE)) * 0.06
        if not safe:
            score -= 10_000.0
        return score

    def _ranked_choices(self, board, target):
        ranked = []
        for direction in DIRECTIONS:
            next_board, gained, _ = self._slide(board, direction)
            if next_board == board:
                continue
            empties = [(row, col) for row in range(SIZE) for col in range(SIZE) if not next_board[row][col]]
            safe = True
            if len(empties) == 1:
                # The next spawn fills the only empty cell; every possible value
                # must still leave a legal move for this direction to be safe.
                row, col = empties[0]
                for value in (2, 4):
                    probe = [line[:] for line in next_board]
                    probe[row][col] = value
                    if not self._legal(probe):
                        safe = False
                        break
            wins = any(value >= target for line in next_board for value in line)
            ranked.append({"direction": direction, "gained": gained, "empties": len(empties),
                           "safe": safe, "wins": wins,
                           "score": self._board_value(next_board, gained, target, safe)})
        ranked.sort(key=lambda item: item["score"], reverse=True)
        return ranked

    def hint(self, data):
        """Suggest a legal, reasonably safe slide without touching the position."""
        if not isinstance(data, dict) or not self._valid_board(data.get("board")):
            return Turn("方阵还没摆好，先点「再来一局」吧。", generated=True)
        over = data.get("over", "")
        if over == "won":
            return Turn("这一局已经合出目标啦，点「再来一局」可以再摆一个方阵。", generated=True)
        if over == "lost":
            return Turn("棋盘已经没有可滑动的方向了，这局先收住；想复盘哪一步可以问我。", generated=True)
        if over:
            return Turn("这一局已经收起来了，想玩时再点「再来一局」。", generated=True)
        target = self._number(data.get("target"), self.target)
        if target < 2:
            target = self.target
        ranked = self._ranked_choices(data["board"], target)
        if not ranked:
            return Turn("四个方向都滑不动了，这局就到这里。", generated=True)
        best = ranked[0]
        label = DIRECTION_LABELS[best["direction"]]
        if best["wins"]:
            return Turn(f"可以试试「{label}」：这一步就能合出 {target}，直接赢下这一局！",
                        "impressed", generated=True)
        details = []
        if best["gained"]:
            details.append(f"能合并得 {best['gained']} 分")
        details.append(f"滑完还剩 {best['empties']} 个空格")
        if best["safe"]:
            advice = "这一步比较稳，不用太担心新方块落在哪。"
        elif best["gained"]:
            advice = "不过滑完只剩一个空格，要留神新方块落在哪一格；也可以先少拿点分，换一个更松快的方向。"
        else:
            advice = "不过滑完只剩一个空格，要留神新方块落在哪一格。"
        return Turn(f"可以试试「{label}」：{'，'.join(details)}。{advice}", "playful", generated=True)

    # ------------------------------------------------------------------ presentation
    def opening(self, data):
        return Turn("2048 方阵摆好了：上下左右滑动，让相同数字撞在一起合成更大的方块，合出 2048 就赢。"
                    "每滑一次都会随机多出一个新方块；滑不动就换个方向，也可以撤销上一步。",
                    "playful", generated=True)

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    def instructions(self, data):
        target = self._number(data.get("target"), self.target) if isinstance(data, dict) else self.target
        if target < 2:
            target = self.target
        limit = self._undo_limit(data) if isinstance(data, dict) else self.undo_limit
        undo_text = (f"可撤销最近 {limit} 步，恢复上一步的棋盘与分数，最高分记录保留。" if limit
                     else "本局不提供撤销。")
        return ("4×4 方阵。用方向按钮、键盘方向键/WASD 或在棋盘上滑动，所有方块会一起滑到该方向的尽头；"
                "两个相同数字相撞就合成一个，并把合成后的数字计入得分，每个方块在一次滑动中最多参与一次合并。"
                "每次有效滑动后，会在随机空格出现一个新方块：出现 2 的概率 90%，出现 4 的概率 10%。"
                "滑不动的方向不算一步，也不会生成新方块。"
                f"合出 {target} 即达成目标并获胜；棋盘填满且四个方向都滑不动则本局结束。{undo_text}")

    def describe_action(self, data, text):
        kind, direction = _parse_action(text)
        if kind == "move":
            label = DIRECTION_LABELS[direction]
            board = data.get("board") if isinstance(data, dict) else None
            if self._valid_board(board) and direction not in self._legal(board):
                return f"尝试{label}滑动方阵，但滑不动。"
            return f"{label}滑动方阵。"
        if kind == "undo":
            return "撤销上一步，把方阵恢复原样。"
        return "尝试操作 2048 方阵，但这一步无法识别。"

    def public(self, data, viewer="human"):
        source = data if isinstance(data, dict) else {}
        board = self._copy_board(source.get("board"))
        score = max(0, self._number(source.get("score"), 0))
        moves = max(0, self._number(source.get("moves"), 0))
        target = self._number(source.get("target"), self.target)
        if target < 2:
            target = self.target
        over = source.get("over", "")
        status = over if over in {"won", "lost", "stopped"} else "playing"
        history = source.get("history")
        return {"board": board, "score": score, "moves": moves, "target": target,
                "max_tile": self._max_tile(board), "best_score": max(score, self._number(source.get("best_score"), 0)),
                "legal_actions": self._legal(board) if status == "playing" else [],
                "undo_available": status == "playing" and isinstance(history, list) and bool(history),
                "last_move": copy.deepcopy(source.get("last_move")), "status": status}

    def scene_details(self, view):
        source = view if isinstance(view, dict) else {}
        score = max(0, self._number(source.get("score"), 0))
        moves = max(0, self._number(source.get("moves"), 0))
        target = self._number(source.get("target"), self.target)
        if target < 2:
            target = self.target
        max_tile = max(0, self._number(source.get("max_tile"), 0))
        last = source.get("last_move")
        summary = ""
        if isinstance(last, dict):
            if last.get("action") == "undo":
                summary = "撤销了上一步，恢复滑动前的方阵"
            else:
                label = DIRECTION_LABELS.get(last.get("direction"))
                if label:
                    summary = f"{label}滑动"
                    gained = self._number(last.get("gained"), 0)
                    if gained:
                        summary += f"，合并得 {gained} 分"
                    spawned = last.get("spawned")
                    if isinstance(spawned, dict) and self._number(spawned.get("value"), 0):
                        summary += f"，新出现 {spawned['value']}"
        legal = source.get("legal_actions")
        return {"score": score, "best_score": max(score, self._number(source.get("best_score"), 0)),
                "moves": moves, "max_tile": max_tile, "target": target,
                "progress": f"{max_tile}/{target}", "undo_available": bool(source.get("undo_available")),
                "legal_actions": [DIRECTION_LABELS[item] for item in legal
                                  if isinstance(item, str) and item in DIRECTION_LABELS]
                if isinstance(legal, list) else [],
                "last_move": summary}

    def concede(self, data):
        if isinstance(data, dict) and not data.get("over"):
            data["over"] = "stopped"
        return Turn("这局先收在这里，方阵替你留在原处。想继续时点「再来一局」。",
                    "relaxed", finished=True, outcome="stopped", generated=True)
