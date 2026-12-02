"""Gomoku and Chinese chess using the public web-game contract."""

import asyncio
import json
import re

from .game_api import Game, Turn


def object_input(text):
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


async def choose_action(speak, title, options, state, fallback):
    """The model chooses only from legal actions; rules always resolve locally."""
    response = await speak(
        "你是正在网页游戏中实际参与的伙伴。按人格与公开局势选择一项合法操作，"
        "候选已按本地棋力排序，优先靠前的着法。只输出 JSON：{\"action\":\"候选中的 id\",\"line\":\"随口的一句接话\"}。"
        "line 最多60字，可以接刚才的小梗或表达玩心；不重复坐标、不每次催下棋、不虚构后续结果，不输出推理。",
        {"game": title, "choices": options, "state": state}, "")
    try:
        raw = response.strip()
        if raw.startswith("```"):
            raw = "\n".join(raw.splitlines()[1:-1])
        value = json.loads(raw)
        if isinstance(value, dict) and value.get("action") in {item["id"] for item in options}:
            return value["action"], str(value.get("line", ""))[:160]
    except (ValueError, TypeError):
        pass
    return fallback, ""


class GomokuGame(Game):
    companion_speech = True
    player_roles = {"human": "用户玩家执黑，先走", "ai": "你，AI伙伴执白，后走"}
    name = "五子棋"
    aliases = {"gomoku", "五子棋", "五子连珠"}
    description = "你执黑，我执白。落下一子，也聊一会儿。"
    icon = "◉"
    category = "棋类对弈"
    duration = "5–15 分钟"
    web_script = "games/gomoku.js"
    directions = ((1, 0), (0, 1), (1, 1), (1, -1))

    def start(self, config, rng):
        return {"board": [[0] * 15 for _ in range(15)], "next": "human", "moves": [], "winning": []}

    def controls(self, data):
        return {"type": "custom", "concede_label": "这局认输"}

    def instructions(self, data):
        return "15×15 自由五子棋，无禁手；你黑先、伙伴白后，横竖斜连续五子或以上获胜。棋盘点击落子，AI 落子期间等待。"

    def opening(self, data):
        return Turn("你执黑先走，我执白。横、竖、斜连成五子就赢，没有禁手。点棋盘交叉点落子吧。")

    def describe_action(self, data, text):
        move = object_input(text)
        x, y = move.get("x"), move.get("y")
        return f"黑子落在 {chr(65 + x)}{y + 1}。" if type(x) is int and type(y) is int and 0 <= x < 15 and 0 <= y < 15 else "我选了一个落点。"

    def public(self, data, viewer="human"):
        return {"board": data["board"], "next": data["next"], "last_move": data["moves"][-1] if data["moves"] else None,
                "move_count": len(data["moves"]), "winning": data["winning"], "rules": self.instructions(data),
                "recent_moves": [{"actor": "ai" if move["color"] == 2 else "human",
                                  "piece": "白子" if move["color"] == 2 else "黑子",
                                  "to": f"{chr(65 + move['x'])}{move['y'] + 1}"}
                                 for move in data["moves"][-6:]]}

    def line(self, board, x, y, dx, dy, color):
        points = [[x, y]]
        for sign in (-1, 1):
            nx, ny = x + sign * dx, y + sign * dy
            while 0 <= nx < 15 and 0 <= ny < 15 and board[ny][nx] == color:
                points.append([nx, ny])
                nx, ny = nx + sign * dx, ny + sign * dy
        return points

    def place(self, data, x, y, color):
        data["board"][y][x] = color
        data["moves"].append({"x": x, "y": y, "color": color})
        for dx, dy in self.directions:
            points = self.line(data["board"], x, y, dx, dy, color)
            if len(points) >= 5:
                data["winning"], data["next"] = points, "finished"
                return Turn("这条线连起来了！" + ("你赢啦。" if color == 1 else "这次让我连成五子啦。"),
                            "impressed" if color == 1 else "smug", True, "user_won" if color == 1 else "bot_won")
        if len(data["moves"]) == 225:
            data["next"] = "finished"
            return Turn("棋盘下满了，这局和棋。我们谁也没轻易让步呢。", "relaxed", True, "draw")
        data["next"] = "ai" if color == 1 else "human"
        return None

    def advance(self, data, text, rng):
        move = object_input(text)
        x, y = move.get("x"), move.get("y")
        if data["next"] != "human":
            return Turn("等我把这一子落好，我们再继续。", generated=True)
        if type(x) is not int or type(y) is not int or not (0 <= x < 15 and 0 <= y < 15) or data["board"][y][x]:
            return Turn("选一个还没有棋子的交叉点吧。", generated=True)
        return self.place(data, x, y, 1) or Turn(f"黑子落在 {chr(65 + x)}{y + 1}。轮到我想一想。", generated=True)

    def candidates(self, data):
        board = data["board"]
        occupied = [(x, y) for y in range(15) for x in range(15) if board[y][x]]
        points = {(x + dx, y + dy) for x, y in occupied for dx in range(-2, 3) for dy in range(-2, 3)
                  if 0 <= x + dx < 15 and 0 <= y + dy < 15 and not board[y + dy][x + dx]}
        return sorted(points) if points else [(7, 7)]

    def score(self, board, x, y, color):
        total = 0
        for dx, dy in self.directions:
            length, opened = 1, 0
            for sign in (-1, 1):
                nx, ny = x + sign * dx, y + sign * dy
                while 0 <= nx < 15 and 0 <= ny < 15 and board[ny][nx] == color:
                    length += 1
                    nx, ny = nx + sign * dx, ny + sign * dy
                if 0 <= nx < 15 and 0 <= ny < 15 and not board[ny][nx]:
                    opened += 1
            if length >= 5:
                return 1000000
            total += {1: 1, 2: 14, 3: 180, 4: 8000}[min(4, length)] * (opened * opened if opened else 0)
        return total

    def ranked(self, data):
        board = data["board"]
        return sorted(self.candidates(data), key=lambda p: (
            max(self.score(board, *p, 2) * 1.1, self.score(board, *p, 1)),
            -abs(p[0] - 7) - abs(p[1] - 7)), reverse=True)

    def ai_delay(self, data):
        return 0.35 if data["next"] == "ai" else None

    async def ai_turn(self, data, rng, speak):
        if data["next"] != "ai":
            return Turn("我在等你的黑子。", generated=True)
        candidates = self.ranked(data)
        forced = next((p for p in candidates if self.score(data["board"], *p, 2) == 1000000), None)
        forced = forced or next((p for p in candidates if self.score(data["board"], *p, 1) == 1000000), None)
        x, y = forced or candidates[0]
        line = ""
        if not forced:
            options = [{"id": f"{px},{py}", "label": f"{chr(65 + px)}{py + 1}"} for px, py in candidates[:5]]
            selected, line = await choose_action(speak, self.name, options, self.public(data), f"{x},{y}")
            x, y = map(int, selected.split(","))
        result = self.place(data, x, y, 2)
        if result:
            return result
        return Turn(f"我把白子放在 {chr(65 + x)}{y + 1}。轮到你了。", generated=True, companion_line=line)

    def hint(self, data):
        if data["next"] != "human":
            return Turn("我还在落子，等我一下就好。", generated=True)
        x, y = self.ranked(data)[0]
        return Turn(f"可以看看 {chr(65 + x)}{y + 1} 附近：既留意自己的连线，也别忘了堵住我的机会。")

    def concede(self, data):
        data["next"] = "finished"
        return Turn("这局先让我赢一次。棋盘给你收好了，想再来我们就重新摆。", "smug", True, "bot_won")


class XiangqiGame(Game):
    companion_speech = True
    player_roles = {"human": "用户玩家执红方", "ai": "你，AI伙伴执黑方"}
    name = "中国象棋"
    aliases = {"xiangqi", "中国象棋", "象棋"}
    description = "你执红先走，我执黑应战。楚河汉界，慢慢来。"
    icon = "帥"
    category = "棋类对弈"
    duration = "10–30 分钟"
    web_script = "games/xiangqi.js"
    values = {"K": 10000, "R": 900, "C": 450, "H": 400, "E": 210, "A": 210, "P": 100}
    labels = {"rK": "帅", "rR": "车", "rH": "马", "rE": "相", "rA": "仕", "rC": "炮", "rP": "兵",
              "bK": "将", "bR": "车", "bH": "马", "bE": "象", "bA": "士", "bC": "炮", "bP": "卒"}

    def start(self, config, rng):
        board = [[""] * 9 for _ in range(10)]
        for color, back, cannon, pawn in (("b", 0, 2, 3), ("r", 9, 7, 6)):
            board[back] = [color + kind for kind in "RHEAKAEHR"]
            for x in (1, 7):
                board[cannon][x] = color + "C"
            for x in (0, 2, 4, 6, 8):
                board[pawn][x] = color + "P"
        return {"board": board, "next": "human", "moves": [], "quiet": 0,
                "positions": [self.position(board, "r")], "checks": [], "captured": [], "checked": False}

    def controls(self, data):
        return {"type": "custom", "concede_label": "这局认输"}

    def opening(self, data):
        return Turn("你执红先走，我执黑。先点自己的棋子，再点亮起的落点；将军时必须应将，困毙也算负。这是休闲对局，三次重复局面和六十回合未吃子会收为和棋，长将者判负。")

    def instructions(self, data):
        return ("标准棋子走法：马有蹩腿，象不过河且受塞象眼，炮隔一子吃子，兵卒过河可横走，将帅不可照面。"
                "不能送将，必须应将；无合法着法判负。休闲规则：三次重复局面和棋，持续长将者判负；120步未吃子和棋。未实现竞赛长捉裁决。")

    def position(self, board, color):
        return "/".join(",".join(row) for row in board) + ":" + color

    def palace(self, x, y, color):
        return 3 <= x <= 5 and (7 <= y <= 9 if color == "r" else 0 <= y <= 2)

    def pseudo(self, board, x, y):
        piece = board[y][x]
        if not piece:
            return []
        color, kind = piece
        result = []
        def add(nx, ny):
            if 0 <= nx < 9 and 0 <= ny < 10 and not board[ny][nx].startswith(color):
                result.append((nx, ny))
        if kind in {"R", "C"}:
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nx, ny, screen = x + dx, y + dy, False
                while 0 <= nx < 9 and 0 <= ny < 10:
                    target = board[ny][nx]
                    if kind == "R":
                        if not target.startswith(color):
                            result.append((nx, ny))
                        if target:
                            break
                    elif not screen:
                        if target:
                            screen = True
                        else:
                            result.append((nx, ny))
                    elif target:
                        if not target.startswith(color):
                            result.append((nx, ny))
                        break
                    nx, ny = nx + dx, ny + dy
        elif kind == "H":
            for dx, dy in ((2, 1), (2, -1), (-2, 1), (-2, -1), (1, 2), (-1, 2), (1, -2), (-1, -2)):
                bx, by = x + (dx // 2 if abs(dx) == 2 else 0), y + (dy // 2 if abs(dy) == 2 else 0)
                if 0 <= bx < 9 and 0 <= by < 10 and not board[by][bx]:
                    add(x + dx, y + dy)
        elif kind == "E":
            for dx, dy in ((2, 2), (2, -2), (-2, 2), (-2, -2)):
                nx, ny = x + dx, y + dy
                if 0 <= nx < 9 and 0 <= ny < 10 and (ny >= 5 if color == "r" else ny <= 4) and not board[y + dy // 2][x + dx // 2]:
                    add(nx, ny)
        elif kind == "A":
            for dx, dy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
                if self.palace(x + dx, y + dy, color):
                    add(x + dx, y + dy)
        elif kind == "K":
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                if self.palace(x + dx, y + dy, color):
                    add(x + dx, y + dy)
            for dy in (-1, 1):
                ny = y + dy
                while 0 <= ny < 10:
                    if board[ny][x]:
                        if board[ny][x] == ("bK" if color == "r" else "rK"):
                            result.append((x, ny))
                        break
                    ny += dy
        elif kind == "P":
            add(x, y + (-1 if color == "r" else 1))
            if (y <= 4 if color == "r" else y >= 5):
                add(x - 1, y)
                add(x + 1, y)
        return result

    def in_check(self, board, color):
        king = next(((x, y) for y in range(10) for x in range(9) if board[y][x] == color + "K"), None)
        if king is None:
            return True
        enemy = "b" if color == "r" else "r"
        return any(king in self.pseudo(board, x, y) for y in range(10) for x in range(9) if board[y][x].startswith(enemy))

    def moved(self, board, move):
        sx, sy, tx, ty = move
        result = [row[:] for row in board]
        result[ty][tx], result[sy][sx] = result[sy][sx], ""
        return result

    def legal(self, board, color):
        result = []
        for y in range(10):
            for x in range(9):
                if board[y][x].startswith(color):
                    for nx, ny in self.pseudo(board, x, y):
                        move = (x, y, nx, ny)
                        if not self.in_check(self.moved(board, move), color):
                            result.append(move)
        return result

    def public(self, data, viewer="human"):
        return {"board": data["board"], "next": data["next"], "checked": data["checked"],
                "legal_moves": self.legal(data["board"], "r") if data["next"] == "human" else [],
                "last_move": data["moves"][-1] if data["moves"] else None, "move_count": len(data["moves"]),
                "captured": data["captured"], "quiet": data["quiet"], "rules": self.instructions(data),
                "recent_moves": [{"actor": "ai" if move["piece"].startswith("b") else "human",
                                  "piece": self.labels[move["piece"]],
                                  "from": f"{chr(65 + move['from'][0])}{move['from'][1] + 1}",
                                  "to": f"{chr(65 + move['to'][0])}{move['to'][1] + 1}",
                                  "captured": self.labels.get(move.get("captured"), "")}
                                 for move in data["moves"][-6:]]}

    def notation(self, move):
        return f"{chr(65 + move[0])}{move[1] + 1}→{chr(65 + move[2])}{move[3] + 1}"

    def describe_action(self, data, text):
        action = object_input(text)
        source, target = action.get("from"), action.get("to")
        if (isinstance(source, list) and isinstance(target, list) and len(source) == len(target) == 2
                and all(type(value) is int for value in source + target)
                and 0 <= source[0] < 9 and 0 <= source[1] < 10 and 0 <= target[0] < 9 and 0 <= target[1] < 10):
            return "红方走棋：" + self.notation(tuple(source + target))
        return "我选了一步棋。"

    def place(self, data, move, color):
        sx, sy, tx, ty = move
        piece, captured = data["board"][sy][sx], data["board"][ty][tx]
        data["board"] = self.moved(data["board"], move)
        data["moves"].append({"from": [sx, sy], "to": [tx, ty], "piece": piece, "captured": captured})
        if captured:
            data["captured"].append(captured)
        data["quiet"] = 0 if captured else data["quiet"] + 1
        opponent = "b" if color == "r" else "r"
        data["checked"] = self.in_check(data["board"], opponent)
        data["checks"].append({"color": color, "check": data["checked"]})
        next_moves = self.legal(data["board"], opponent)
        if not next_moves:
            data["next"] = "finished"
            reason = "将死" if data["checked"] else "困毙"
            return Turn(f"{reason}！" + ("红方获胜，这局你赢了。" if color == "r" else "黑方获胜，这局让我赢了一次。"),
                        "impressed" if color == "r" else "smug", True, "user_won" if color == "r" else "bot_won")
        position = self.position(data["board"], opponent)
        data["positions"].append(position)
        occurrences = [i for i, item in enumerate(data["positions"]) if item == position]
        if len(occurrences) >= 3:
            cycle = data["checks"][occurrences[-3]:]
            checkers = [side for side in ("r", "b") if any(item["color"] == side for item in cycle)
                        and all(item["check"] for item in cycle if item["color"] == side)]
            data["next"] = "finished"
            if len(checkers) == 1:
                return Turn("局面三次重复，" + ("红方" if checkers[0] == "r" else "黑方") + "持续长将，按休闲规则判负。",
                            "relaxed", True, "bot_won" if checkers[0] == "r" else "user_won")
            return Turn("同一局面出现三次，我们把这一局收为和棋。", "relaxed", True, "draw")
        if data["quiet"] >= 120:
            data["next"] = "finished"
            return Turn("已经六十回合没有吃子，这局按休闲规则和棋。", "relaxed", True, "draw")
        data["next"] = "ai" if opponent == "b" else "human"
        return None

    def advance(self, data, text, rng):
        action = object_input(text)
        source, target = action.get("from"), action.get("to")
        if data["next"] != "human":
            return Turn("等我走完黑方这一手，再轮到你。", generated=True)
        if not (isinstance(source, list) and isinstance(target, list) and len(source) == len(target) == 2
                and all(type(value) is int for value in source + target)):
            return Turn("先选红方棋子，再选一个亮起的合法落点。", generated=True)
        move = tuple(source + target)
        if move not in self.legal(data["board"], "r"):
            return Turn("这一步走不到，或会让帅受攻击。选亮起的落点吧。", generated=True)
        piece = data["board"][source[1]][source[0]]
        return self.place(data, move, "r") or Turn(f"你走{self.labels[piece]}：{self.notation(move)}。轮到我了。", generated=True)

    def evaluate(self, board):
        score = 0
        for y, row in enumerate(board):
            for x, piece in enumerate(row):
                if piece:
                    color, kind = piece
                    value = self.values[kind]
                    if kind == "P":
                        progress = y if color == "b" else 9 - y
                        value += 20 * progress + (70 if progress >= 5 else 0)
                    elif kind in {"R", "C", "H"}:
                        value += 5 * (4 - abs(x - 4))
                    score += value if color == "b" else -value
        return score

    def ranked(self, board, color):
        moves = self.legal(board, color)
        sign = 1 if color == "b" else -1
        enemy = "r" if color == "b" else "b"
        ordered = sorted(moves, key=lambda move: sign * self.evaluate(self.moved(board, move))
                         + (60 if self.in_check(self.moved(board, move), enemy) else 0), reverse=True)
        ranked = []
        for move in ordered[:12]:
            after = self.moved(board, move)
            replies = self.legal(after, enemy)
            if not replies:
                value = 100000
            else:
                # A shallow, deterministic reply search keeps the companion
                # responsive without an external chess engine dependency.
                value = min(sign * self.evaluate(self.moved(after, reply)) for reply in replies)
            ranked.append((value, move))
        return sorted(ranked, key=lambda item: item[0], reverse=True)

    def ai_delay(self, data):
        return 0.35 if data["next"] == "ai" else None

    async def ai_turn(self, data, rng, speak):
        if data["next"] != "ai":
            return Turn("轮到你执红走棋。", generated=True)
        ranked = await asyncio.to_thread(self.ranked, data["board"], "b")
        if not ranked:
            data["next"] = "finished"
            return Turn("我没有合法着法了，这局红方获胜。", "impressed", True, "user_won")
        best_score, move = ranked[0]
        options = [{"id": ",".join(map(str, candidate)), "label": self.notation(candidate)}
                   for score, candidate in ranked[:4] if score >= best_score - 80]
        line = ""
        if best_score < 100000 and len(options) > 1:
            selected, line = await choose_action(speak, self.name, options,
                {"board": data["board"], "last_move": data["moves"][-1] if data["moves"] else None}, options[0]["id"])
            move = tuple(map(int, selected.split(",")))
        piece = data["board"][move[1]][move[0]]
        result = self.place(data, move, "b")
        if result:
            return result
        facts = f"我走{self.labels[piece]}：{self.notation(move)}。" + ("将军，记得应将。" if data["checked"] else "轮到你了。")
        return Turn(facts, generated=True, companion_line=line)

    def hint(self, data):
        if data["next"] != "human":
            return Turn("先等我走好这一手，棋盘会亮起你的合法落点。", generated=True)
        moves = self.legal(data["board"], "r")
        move = min(moves, key=lambda item: self.evaluate(self.moved(data["board"], item))) if moves else None
        return Turn("可以考虑 " + self.notation(move) + "，也留意帅的安全。" if move else "当前没有合法走法。")

    def concede(self, data):
        data["next"] = "finished"
        return Turn("这局先收好，让我得意一小会儿。下次我们再摆一盘。", "smug", True, "bot_won")
