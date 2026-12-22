"""Chinese chess rules and local opponent."""

import asyncio

from .board_games import object_input, pvp_active, pvp_meta, pvp_result, pvp_seat_names
from .game_api import BOARD_GAMES, Game, Turn


class XiangqiGame(Game):
    companion_speech = True
    player_roles = {"human": "用户玩家执红方", "ai": "你，AI伙伴执黑方"}
    name = "中国象棋"
    short_name = "象棋"
    aliases = {"xiangqi", "中国象棋", "象棋"}
    description = "你执红先走，我执黑应战。楚河汉界，慢慢来。"
    icon = "帥"
    category = BOARD_GAMES
    duration = "10–30 分钟"
    web_script = "games/xiangqi.js"
    quick_messages = (("聊聊这步", "你怎么看刚才的着法？先分析思路，不替我走棋。"),
                      ("怎么应对？", "现在有哪些值得留意的威胁？先和我聊聊局面。"))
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
        data = {"board": board, "next": "human", "moves": [], "quiet": 0,
                "positions": [self.position(board, "r")], "checks": [], "captured": [], "checked": False}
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

    def opening(self, data):
        if pvp_active(data):
            first, second = pvp_seat_names(data)
            return Turn(f"双人象棋开始：{first} 执红先手，{second} 执黑后手。先点自己的棋子，再点亮起的落点；"
                        "将军时必须应将，困毙也算负。这是休闲对局，三次重复局面和棋，持续长将者判负，"
                        "六十回合未吃子收为和棋。", generated=True)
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
        pvp = pvp_active(data)
        if pvp:
            side = "r" if data["next"] == "human" else "b" if data["next"] == "ai" else ""
            legal_moves = self.legal(data["board"], side) if side else []
            recent = []
            for move in data["moves"][-6:]:
                item = self.describe_move(move)
                item["seat"] = 0 if move["piece"].startswith("r") else 1
                recent.append(item)
            coordinates = "列A起，行1起；.=空位，r=红方，b=黑方"
        else:
            legal_moves = self.legal(data["board"], "r") if data["next"] == "human" else []
            recent = [self.describe_move(move) for move in data["moves"][-6:]]
            coordinates = "列A起，行1起；.=空位，r=用户红方，b=AI黑方"
        view = {"board": data["board"], "next": data["next"], "checked": data["checked"],
                "coordinates": coordinates, "legal_moves": legal_moves,
                "last_move": data["moves"][-1] if data["moves"] else None, "move_count": len(data["moves"]),
                "captured": data["captured"], "quiet": data["quiet"], "rules": self.instructions(data),
                "recent_moves": recent}
        if pvp:
            view.update({"pvp": True, "seat_names": pvp_seat_names(data), "sides": ["红方", "黑方"],
                         "outcome": pvp_result(data)})
        return view

    def describe_move(self, move):
        return {"actor": "ai" if move["piece"].startswith("b") else "human", "piece": self.labels[move["piece"]],
                "from": f"{chr(65 + move['from'][0])}{move['from'][1] + 1}",
                "to": f"{chr(65 + move['to'][0])}{move['to'][1] + 1}",
                "captured": self.labels.get(move.get("captured"), "")}

    def scene_details(self, view):
        moves = view.get("recent_moves", [])[-6:]
        if not moves and view.get("last_move"):
            moves = [self.describe_move(view["last_move"])]
        details = {"move_count": view.get("move_count", 0), "next": view.get("next", ""),
                   "checked": view.get("checked", False), "recent_moves": moves}
        if view.get("pvp"):
            details["pvp"] = True
            details["seat_names"] = list(view.get("seat_names") or [])
        return details

    def notation(self, move):
        return f"{chr(65 + move[0])}{move[1] + 1}→{chr(65 + move[2])}{move[3] + 1}"

    def describe_action(self, data, text):
        action = object_input(text)
        source, target = action.get("from"), action.get("to")
        if (isinstance(source, list) and isinstance(target, list) and len(source) == len(target) == 2
                and all(type(value) is int for value in source + target)
                and 0 <= source[0] < 9 and 0 <= source[1] < 10 and 0 <= target[0] < 9 and 0 <= target[1] < 10):
            if pvp_active(data):
                side = "黑方" if data.get("next") == "ai" else "红方"
                return f"{side}走棋：" + self.notation(tuple(source + target))
            return "红方走棋：" + self.notation(tuple(source + target))
        return "选择了一步棋。" if pvp_active(data) else "我选了一步棋。"

    def place(self, data, move, color):
        pvp = pvp_active(data)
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
            if pvp:
                names = pvp_seat_names(data)
                outcome = "user_won" if color == "r" else "bot_won"
                data["outcome"] = outcome
                return Turn(f"{reason}！{names[0] if color == 'r' else names[1]} 拿下这一局。",
                            "relaxed", True, outcome, generated=True)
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
                if pvp:
                    names = pvp_seat_names(data)
                    loser = 0 if checkers[0] == "r" else 1
                    outcome = "bot_won" if checkers[0] == "r" else "user_won"
                    data["outcome"] = outcome
                    return Turn(f"局面三次重复，{names[loser]} 持续长将，按休闲规则判负，{names[1 - loser]} 获胜。",
                                "relaxed", True, outcome, generated=True)
                return Turn("局面三次重复，" + ("红方" if checkers[0] == "r" else "黑方") + "持续长将，按休闲规则判负。",
                            "relaxed", True, "bot_won" if checkers[0] == "r" else "user_won")
            if pvp:
                data["outcome"] = "draw"
                return Turn("同一局面出现三次，这局收为和棋。", "relaxed", True, "draw", generated=True)
            return Turn("同一局面出现三次，我们把这一局收为和棋。", "relaxed", True, "draw")
        if data["quiet"] >= 120:
            data["next"] = "finished"
            if pvp:
                data["outcome"] = "draw"
                return Turn("已经六十回合没有吃子，这局按休闲规则和棋。", "relaxed", True, "draw", generated=True)
            return Turn("已经六十回合没有吃子，这局按休闲规则和棋。", "relaxed", True, "draw")
        data["next"] = "ai" if opponent == "b" else "human"
        return None

    def advance(self, data, text, rng):
        if pvp_active(data):
            return self._advance_pvp(data, text)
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

    def _advance_pvp(self, data, text):
        side = data.get("next")
        if side == "finished":
            return Turn("这一局已经结束，可以点“再来一局”重新开始。", "relaxed", generated=True)
        if side not in {"human", "ai"}:
            return Turn("这一局的状态有点异常，可以点“再来一局”重新开始。", generated=True)
        color = "r" if side == "human" else "b"
        action = object_input(text)
        source, target = action.get("from"), action.get("to")
        if not (isinstance(source, list) and isinstance(target, list) and len(source) == len(target) == 2
                and all(type(value) is int for value in source + target)):
            return Turn("先选自己的棋子，再选一个亮起的合法落点。", generated=True)
        move = tuple(source + target)
        if move not in self.legal(data["board"], color):
            return Turn("这一步走不到，或会让自己的将帅受攻击。选亮起的落点吧。", generated=True)
        piece = data["board"][source[1]][source[0]]
        result = self.place(data, move, color)
        if result:
            return result
        names = pvp_seat_names(data)
        seat = 0 if color == "r" else 1
        notice = "将军！" if data["checked"] else ""
        return Turn(f"{names[seat]} 走{self.labels[piece]}：{self.notation(move)}。{notice}轮到 {names[1 - seat]}。",
                    generated=True)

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
        if pvp_active(data):
            return None
        return 0.35 if data["next"] == "ai" else None

    async def ai_turn(self, data, rng, speak):
        if pvp_active(data):
            return Turn("双人对战由两位玩家轮流走棋，不需要 AI 代走。", "relaxed", generated=True)
        if data["next"] != "ai":
            return Turn("轮到你执红走棋。", generated=True)
        ranked = await asyncio.to_thread(self.ranked, data["board"], "b")
        if not ranked:
            data["next"] = "finished"
            return Turn("我没有合法着法了，这局红方获胜。", "impressed", True, "user_won")
        _, move = ranked[0]
        piece = data["board"][move[1]][move[0]]
        result = self.place(data, move, "b")
        if result:
            return result
        facts = f"我走{self.labels[piece]}：{self.notation(move)}。" + ("将军，记得应将。" if data["checked"] else "轮到你了。")
        return Turn(facts, generated=True)

    def hint(self, data):
        if pvp_active(data):
            return self._pvp_hint(data)
        if data["next"] != "human":
            return Turn("先等我走好这一手，棋盘会亮起你的合法落点。", generated=True)
        moves = self.legal(data["board"], "r")
        move = min(moves, key=lambda item: self.evaluate(self.moved(data["board"], item))) if moves else None
        return Turn("可以考虑 " + self.notation(move) + "，也留意帅的安全。" if move else "当前没有合法走法。")

    def _pvp_hint(self, data):
        side = data.get("next")
        if side == "finished":
            return Turn("这一局已经结束，不用再提示啦。", "relaxed", generated=True)
        if side not in {"human", "ai"}:
            return Turn("这一局的状态有点异常，暂时没有提示。", generated=True)
        color = "r" if side == "human" else "b"
        ranked = self.ranked(data["board"], color)
        if not ranked:
            return Turn("当前没有合法走法。", "relaxed", generated=True)
        move = ranked[0][1]
        return Turn(f"提示：可以考虑 {self.notation(move)}，也留意自己的将帅安全。", "playful", generated=True)

    def concede(self, data):
        if pvp_active(data):
            return self._pvp_concede(data)
        data["next"] = "finished"
        return Turn("这局先收好，让我得意一小会儿。下次我们再摆一盘。", "smug", True, "bot_won")

    def _pvp_concede(self, data):
        side = data.get("next")
        names = pvp_seat_names(data)
        if side == "finished":
            return Turn("这一局已经结束，结果不再更改。", "relaxed", True, pvp_result(data), generated=True)
        if side not in {"human", "ai"}:
            return Turn("这一局的状态有点异常，暂时无法记录认输。", generated=True)
        loser, winner = (names[0], names[1]) if side == "human" else (names[1], names[0])
        outcome = "bot_won" if side == "human" else "user_won"
        data["next"] = "finished"
        data["outcome"] = outcome
        return Turn(f"{loser} 认输了，这局由 {winner} 拿下。", "relaxed", True, outcome, generated=True)
