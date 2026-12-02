"""Gomoku rules and tactical AI."""

import json

from .game_api import BOARD_GAMES, Game, Turn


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
    category = BOARD_GAMES
    duration = "5–15 分钟"
    web_script = "games/gomoku.js"
    quick_messages = (("这步怎么样？", "你觉得我刚才这一步怎么样？"),
                      ("教我想想", "能教我怎么分析眼前的局势吗？先聊思路，不要替我出招。"),
                      ("别放水哦", "认真一点，别故意让我，我想好好和你下一局。"))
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
                "coordinates": "列A起，行1起；.=空位，1=用户黑子，2=AI白子",
                "move_count": len(data["moves"]), "winning": data["winning"], "rules": self.instructions(data),
                "recent_moves": [self.describe_move(move) for move in data["moves"][-6:]]}

    @staticmethod
    def describe_move(move):
        return {"actor": "ai" if move["color"] == 2 else "human",
                "piece": "白子" if move["color"] == 2 else "黑子",
                "to": f"{chr(65 + move['x'])}{move['y'] + 1}"}

    def scene_details(self, view):
        moves = view.get("recent_moves", [])[-6:]
        if not moves and view.get("last_move"):
            moves = [self.describe_move(view["last_move"])]
        details = {"move_count": view.get("move_count", 0), "next": view.get("next", ""), "recent_moves": moves}
        if view.get("winning"):
            details["winning_line"] = [f"{chr(65 + x)}{y + 1}" for x, y in view["winning"]]
        return details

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
