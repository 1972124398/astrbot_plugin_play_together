"""Gomoku rules and tactical AI."""

import json

from .game_api import BOARD_GAMES, Game, Turn


def object_input(text):
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def pvp_active(data):
    """True only for the two-player mode injected by the room shell."""
    return isinstance(data, dict) and bool(data.get("pvp"))


def pvp_seat_names(data):
    """Return two display names; never trust the stored list to be well-formed."""
    stored = data.get("seat_names") if isinstance(data, dict) else None
    if not isinstance(stored, (list, tuple)):
        stored = []
    names = []
    for index in range(2):
        value = stored[index] if len(stored) > index else ""
        name = value.strip() if isinstance(value, str) else ""
        names.append(name or f"玩家 {index + 1}")
    return names


def pvp_result(data):
    """The stored terminal outcome of a PvP game, or an empty string."""
    value = data.get("outcome") if isinstance(data, dict) else ""
    return value if value in {"user_won", "bot_won", "draw"} else ""


def pvp_meta(source):
    """Only routing metadata; safe to carry over an explicitly pvp start."""
    if not pvp_active(source):
        return {}
    meta = {"pvp": True}
    stored = source.get("seat_names")
    if (isinstance(stored, (list, tuple)) and len(stored) == 2
            and all(isinstance(name, str) for name in stored)):
        meta["seat_names"] = list(stored)
    return meta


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
        data = {"board": [[0] * 15 for _ in range(15)], "next": "human", "moves": [], "winning": []}
        data.update(pvp_meta(config))
        return data

    def restart(self, config, rng, previous_view):
        data = self.start(config, rng)
        meta = pvp_meta(previous_view)
        if meta.get("pvp"):
            data["pvp"] = True
            if "seat_names" not in data and meta.get("seat_names"):
                data["seat_names"] = meta["seat_names"]
        return data

    def controls(self, data):
        return {"type": "custom", "concede_label": "这局认输"}

    def instructions(self, data):
        if pvp_active(data):
            first, second = pvp_seat_names(data)
            return (f"15×15 自由五子棋，无禁手；{first} 执黑先手、{second} 执白后手，"
                    "横竖斜连续五子或以上获胜。双方轮流点击棋盘交叉点落子。")
        return "15×15 自由五子棋，无禁手；你黑先、伙伴白后，横竖斜连续五子或以上获胜。棋盘点击落子，AI 落子期间等待。"

    def opening(self, data):
        if pvp_active(data):
            first, second = pvp_seat_names(data)
            return Turn(f"双人五子棋开始：{first} 执黑先手，{second} 执白后手。横、竖、斜连成五子或以上获胜，"
                        "没有禁手。点棋盘交叉点落子吧。", generated=True)
        return Turn("你执黑先走，我执白。横、竖、斜连成五子就赢，没有禁手。点棋盘交叉点落子吧。")

    def describe_action(self, data, text):
        move = object_input(text)
        x, y = move.get("x"), move.get("y")
        valid = type(x) is int and type(y) is int and 0 <= x < 15 and 0 <= y < 15
        if pvp_active(data):
            if not valid:
                return "选择了一个落点。"
            return f"{'白子' if data.get('next') == 'ai' else '黑子'}落在 {chr(65 + x)}{y + 1}。"
        return f"黑子落在 {chr(65 + x)}{y + 1}。" if valid else "我选了一个落点。"

    def public(self, data, viewer="human"):
        pvp = pvp_active(data)
        recent = []
        for move in data["moves"][-6:]:
            item = self.describe_move(move)
            if pvp:
                item["seat"] = 0 if move["color"] == 1 else 1
            recent.append(item)
        view = {"board": data["board"], "next": data["next"], "last_move": data["moves"][-1] if data["moves"] else None,
                "coordinates": "列A起，行1起；.=空位，1=黑方，2=白方" if pvp else "列A起，行1起；.=空位，1=用户黑子，2=AI白子",
                "move_count": len(data["moves"]), "winning": data["winning"], "rules": self.instructions(data),
                "recent_moves": recent}
        if pvp:
            view.update({"pvp": True, "seat_names": pvp_seat_names(data), "sides": ["黑方", "白方"],
                         "outcome": pvp_result(data)})
        return view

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
        if view.get("pvp"):
            details["pvp"] = True
            details["seat_names"] = list(view.get("seat_names") or [])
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
                if pvp_active(data):
                    names = pvp_seat_names(data)
                    outcome = "user_won" if color == 1 else "bot_won"
                    data["outcome"] = outcome
                    return Turn(f"{names[0] if color == 1 else names[1]} 连成五子，拿下这一局！",
                                "relaxed", True, outcome, generated=True)
                return Turn("这条线连起来了！" + ("你赢啦。" if color == 1 else "这次让我连成五子啦。"),
                            "impressed" if color == 1 else "smug", True, "user_won" if color == 1 else "bot_won")
        if len(data["moves"]) == 225:
            data["next"] = "finished"
            if pvp_active(data):
                data["outcome"] = "draw"
                return Turn("棋盘下满了，这局和棋。", "relaxed", True, "draw", generated=True)
            return Turn("棋盘下满了，这局和棋。我们谁也没轻易让步呢。", "relaxed", True, "draw")
        data["next"] = "ai" if color == 1 else "human"
        return None

    def advance(self, data, text, rng):
        if pvp_active(data):
            return self._advance_pvp(data, text)
        move = object_input(text)
        x, y = move.get("x"), move.get("y")
        if data["next"] != "human":
            return Turn("等我把这一子落好，我们再继续。", generated=True)
        if type(x) is not int or type(y) is not int or not (0 <= x < 15 and 0 <= y < 15) or data["board"][y][x]:
            return Turn("选一个还没有棋子的交叉点吧。", generated=True)
        return self.place(data, x, y, 1) or Turn(f"黑子落在 {chr(65 + x)}{y + 1}。轮到我想一想。", generated=True)

    def _advance_pvp(self, data, text):
        side = data.get("next")
        if side == "finished":
            return Turn("这一局已经结束，可以点“再来一局”重新开始。", "relaxed", generated=True)
        if side not in {"human", "ai"}:
            return Turn("这一局的状态有点异常，可以点“再来一局”重新开始。", generated=True)
        color = 1 if side == "human" else 2
        move = object_input(text)
        x, y = move.get("x"), move.get("y")
        if type(x) is not int or type(y) is not int or not (0 <= x < 15 and 0 <= y < 15) or data["board"][y][x]:
            return Turn("选一个还没有棋子的交叉点吧。", generated=True)
        result = self.place(data, x, y, color)
        if result:
            return result
        names = pvp_seat_names(data)
        mover, other = (names[0], names[1]) if color == 1 else (names[1], names[0])
        piece = "黑子" if color == 1 else "白子"
        return Turn(f"{mover} 落子 {chr(65 + x)}{y + 1}（{piece}），轮到 {other}。", generated=True)

    def _pvp_finished_outcome(self, data):
        stored = pvp_result(data)
        if stored:
            return stored
        moves = data.get("moves") if isinstance(data.get("moves"), list) else []
        winning = {tuple(point) for point in (data.get("winning") or [])
                   if isinstance(point, (list, tuple)) and len(point) == 2}
        if moves and isinstance(moves[-1], dict) and (moves[-1].get("x"), moves[-1].get("y")) in winning:
            return "user_won" if moves[-1].get("color") == 1 else "bot_won"
        return "draw" if len(moves) >= 225 else ""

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
        if pvp_active(data):
            return None
        return 0.35 if data["next"] == "ai" else None

    async def ai_turn(self, data, rng, speak):
        if pvp_active(data):
            return Turn("双人对战由两位玩家轮流落子，不需要 AI 代走。", "relaxed", generated=True)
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
        if pvp_active(data):
            return self._pvp_hint(data)
        if data["next"] != "human":
            return Turn("我还在落子，等我一下就好。", generated=True)
        x, y = self.ranked(data)[0]
        return Turn(f"可以看看 {chr(65 + x)}{y + 1} 附近：既留意自己的连线，也别忘了堵住我的机会。")

    def _pvp_hint(self, data):
        side = data.get("next")
        if side == "finished":
            return Turn("这一局已经结束，不用再提示啦。", "relaxed", generated=True)
        if side not in {"human", "ai"}:
            return Turn("这一局的状态有点异常，暂时没有提示。", generated=True)
        color = 1 if side == "human" else 2
        board = data["board"]
        points = [point for point in self.candidates(data) if not board[point[1]][point[0]]]
        if not points:
            return Turn("棋盘上已经没有可以落子的地方了。", "relaxed", generated=True)
        other = 3 - color
        x, y = max(points, key=lambda p: (
            self.score(board, p[0], p[1], color) * 1.05 + self.score(board, p[0], p[1], other),
            -abs(p[0] - 7) - abs(p[1] - 7)))
        return Turn(f"提示：可以看看 {chr(65 + x)}{y + 1} 附近，既留意自己的连线，也别忘了堵住对方的机会。",
                    "playful", generated=True)

    def concede(self, data):
        if pvp_active(data):
            return self._pvp_concede(data)
        data["next"] = "finished"
        return Turn("这局先让我赢一次。棋盘给你收好了，想再来我们就重新摆。", "smug", True, "bot_won")

    def _pvp_concede(self, data):
        side = data.get("next")
        names = pvp_seat_names(data)
        if side == "finished":
            return Turn("这一局已经结束，结果不再更改。", "relaxed", True, self._pvp_finished_outcome(data), generated=True)
        if side not in {"human", "ai"}:
            return Turn("这一局的状态有点异常，暂时无法记录认输。", generated=True)
        loser, winner = (names[0], names[1]) if side == "human" else (names[1], names[0])
        outcome = "bot_won" if side == "human" else "user_won"
        data["next"] = "finished"
        data["outcome"] = outcome
        return Turn(f"{loser} 认输了，这局由 {winner} 拿下。", "relaxed", True, outcome, generated=True)
