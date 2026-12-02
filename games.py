"""Web games. Each game owns its rules, public turn facts and AI behavior."""

import random
import re

from .board_games import GomokuGame
from .game_api import BOARD_GAMES, CASUAL_GAMES, STORY_GAMES, Game, GameCategory, Turn
from .prompts import STORY_OPEN_SYSTEM, STORY_SYSTEM
from .xiangqi import XiangqiGame


class NumberGame(Game):
    quick_messages = (("快藏不住啦", "范围越来越小了，你是不是快藏不住啦？"),
                      ("教我想想", "聊聊猜数字的思路吧，不要透露答案，也别替我猜。"))
    name = "猜数字"
    aliases = {"number", "数字", "猜数字"}
    description = "我藏一个数字，你来一点点靠近答案。"
    icon = "#"
    web_script = "games/number.js"

    def public(self, data, viewer="human"):
        return {"range": [data["low"], data["high"]], "chances_left": data["left"],
                "upper": data["upper"], "attempts": data["attempts"], "hinted": data["hinted"]}

    def controls(self, data):
        return {"type": "number", "min": data["low"], "max": data["high"],
                "placeholder": "你猜是几？", "submit": "猜一下", "concede_label": "揭晓答案"}

    def concede(self, data):
        return Turn(f"好，那我揭晓：藏的是 {data['answer']}。这局就先让我得意一下。", "smug", True, "bot_won")

    def start(self, config, rng):
        upper = int(config.get("number_upper", 30))
        attempts = int(config.get("number_attempts", 6))
        return {"answer": rng.randint(1, upper), "upper": upper, "low": 1, "high": upper,
                "left": attempts, "attempts": attempts, "hinted": False}

    def opening(self, data):
        return Turn(f"我藏好了一个 1～{data['upper']} 的整数。你有 {data['attempts']} 次机会，在游戏区填数字来猜吧。")

    def guess(self, text):
        match = re.fullmatch(r"(?:我猜|猜|是不是|是)?\s*(\d{1,3})\s*(?:吗|吧|呢)?[?？!！。]*", text.strip())
        return int(match[1]) if match else None

    def accepts(self, text):
        return self.guess(text) is not None

    def advance(self, data, text, rng):
        guess = self.guess(text)
        if guess is None:
            return Turn("在游戏区填一个整数就好，想收尾也可以点“揭晓答案”。")
        if not data["low"] <= guess <= data["high"]:
            return Turn(f"现在已经缩到 {data['low']}～{data['high']} 了，这次先不算，重新猜一个。")
        data["left"] -= 1
        if guess == data["answer"]:
            return Turn(f"被你猜中了，就是 {guess}！用了 {data['attempts'] - data['left']} 次。想再玩可以点“再来一局”。", "impressed", True, "user_won")
        if data["left"] <= 0:
            return Turn(f"这次机会用完啦，我藏的是 {data['answer']}。想再玩可以点“再来一局”。", "smug", True, "bot_won")
        if guess < data["answer"]:
            data["low"] = guess + 1
            direction = "大"
        else:
            data["high"] = guess - 1
            direction = "小"
        feeling = "nervous" if data["high"] - data["low"] <= 3 else "playful"
        return Turn(f"比 {guess} {direction}。还剩 {data['left']} 次，可以在 {data['low']}～{data['high']} 里猜。", feeling)

    def hint(self, data):
        if data["hinted"]:
            return Turn(f"再透露就快藏不住了。现在范围 {data['low']}～{data['high']}，试一个？")
        data["hinted"] = True
        parity = "偶数" if data["answer"] % 2 == 0 else "奇数"
        return Turn(f"给你一点小线索：它是{parity}。这条提示不占次数。")


MOVES = ("石头", "剪刀", "布")


class RpsGame(Game):
    short_name = "猜拳"
    quick_messages = (("心理战开始", "你觉得我下一拳会怎么想？先别揭晓你的出拳。"),
                      ("不服，再来", "这手我不服，我们认真再较量一下。"))
    name = "石头剪刀布"
    aliases = {"rps", "猜拳", "石头剪刀布", "剪刀石头布"}
    description = "我已经藏好这一拳了。三、二、一！"
    icon = "✌"
    web_script = "games/rps.js"

    def public(self, data, viewer="human"):
        return {"user_wins": data["user_wins"], "your_wins": data["bot_wins"],
                "best_of": data["best_of"], "last_round": data.get("last_round")}

    def controls(self, data):
        return {"type": "choices", "concede_label": "这局算你赢", "choices": [{"value": move, "label": move, "icon": icon}
                for move, icon in zip(MOVES, ("✊", "✌️", "✋"))]}

    def concede(self, data):
        return Turn(f"这局你先认输啦，当前比分是你 {data['user_wins']} : 我 {data['bot_wins']}。", "smug", True, "bot_won")

    def start(self, config, rng):
        best = int(config.get("rps_best_of", 3))
        return {"bot_move": rng.choice(MOVES), "user_wins": 0, "bot_wins": 0, "best_of": best}

    def opening(self, data):
        return Turn(f"{data['best_of']} 局先赢 {data['best_of'] // 2 + 1} 局。我已经出好藏着了，点“石头”“剪刀”或“布”出拳吧，平局重来。")

    def move(self, text):
        text = re.sub(r"[\s!！。?？\ufe0f]", "", text).removeprefix("我出").removeprefix("出")
        return {"✊": "石头", "拳头": "石头", "✌": "剪刀", "✋": "布", "手掌": "布"}.get(text, text) if text else ""

    def accepts(self, text):
        return self.move(text) in MOVES

    def advance(self, data, text, rng):
        user, bot = self.move(text), data["bot_move"]
        if user not in MOVES:
            return Turn("点“石头”“剪刀”或“布”就能出拳。")
        if user == bot:
            result, feeling = "这轮平局，重来", "playful"
        elif (MOVES.index(user) - MOVES.index(bot)) % 3 == 2:
            data["user_wins"] += 1
            result, feeling = "这轮你赢", "sulky"
        else:
            data["bot_wins"] += 1
            result, feeling = "这轮我赢", "smug"
        facts = f"你出{user}，我出{bot}。{result}！你 {data['user_wins']} : 我 {data['bot_wins']}。"
        data["last_round"] = {"human": user, "ai": bot, "result": result}
        needed = data["best_of"] // 2 + 1
        if max(data["user_wins"], data["bot_wins"]) >= needed:
            outcome = "user_won" if data["user_wins"] >= needed else "bot_won"
            facts += "这局结束，想再玩可以点“再来一局”。"
            return Turn(facts, feeling, True, outcome)
        data["bot_move"] = rng.choice(MOVES)
        return Turn(facts + "下一轮也藏好了，继续出拳？", feeling)

    def hint(self, data):
        return Turn("这回谁也不偷看。点“石头”“剪刀”或“布”吧。")


STARTERS = (
    "楼下那只猫今天带来一张纸条，上面写着：人类，你的快递在我手里。",
    "我买了一盆薄荷，第二天它开口问我：今天也要装得很精神吗？",
    "电梯里多了一个按钮，写着“去一个不用早起的星期一”。",
    "小镇上所有雨伞都失踪了，只有鸭子们看上去特别心虚。",
    "便利店老板递给我一颗糖，说吃完就能听见冰箱的心事。",
    "那天的月亮忘记下班，天亮后还挂着一块“再待五分钟”的牌子。",
)


class StoryGame(Game):
    category = STORY_GAMES
    short_name = "故事接龙"
    quick_messages = (("来点反转", "你觉得故事能有什么反转？我们先聊灵感，不要替我续写。"),
                      ("最喜欢谁？", "你最喜欢我们故事里的谁，为什么？"))
    name = "一句话故事接龙"
    aliases = {"story", "故事", "接龙", "故事接龙", "一句话故事接龙"}
    description = "你一句，我一句。看看脑洞会带我们去哪里。"
    icon = "✎"
    web_script = "games/story.js"

    def public(self, data, viewer="human"):
        return {"story": data["lines"], "rounds": data["rounds"], "total_rounds": data["total"]}

    def controls(self, data):
        return {"type": "text", "placeholder": "接下来发生了什么？", "submit": "接上故事", "concede_label": "给故事收尾"}

    def concede(self, data):
        return Turn("", "curious", True, "story_finished", True)

    async def prepare_start(self, data, job, speak):
        data["lines"][0] = job.get("story_line") or await speak(
            STORY_OPEN_SYSTEM, {"previous_start": data["lines"][0]}, data["lines"][0])

    async def complete(self, data, turn, job, speak):
        if not turn.story:
            return turn
        fallback = ("于是，他们决定把这个秘密留到明天再慢慢研究。" if turn.finished else
                    "话音刚落，门外又传来三声敲门声，还有一句小小的“我也想参加”。")
        line = job.get("story_line") or await speak(STORY_SYSTEM, {"lines": data["lines"], "closing": turn.finished}, fallback)
        data["lines"].append(line)
        turn.generated = True
        turn.facts = "我接：" + line + ("\n这段小故事先收在这里，想继续可以点“再来一局”。" if turn.finished else "\n轮到你，在故事输入框接上下一句吧。")
        return turn

    def start(self, config, rng):
        return {"lines": [rng.choice(STARTERS)], "rounds": 0, "total": int(config.get("story_rounds", 4))}

    def opening(self, data):
        return Turn(f"""一起编个小故事，每人一句，先大概接 {data['total']} 轮。
我先来：{data['lines'][0]}
在故事输入框写下你的下一句，我们一起接着编。随时可以点“给故事收尾”。""", generated=True)

    def accepts(self, text):
        return bool(re.match(r"^(?:接|续)[：:]", text.strip()))

    def advance(self, data, text, rng):
        line = re.sub(r"^(?:接|续)[：:]\s*", "", text.strip())
        if not line:
            return Turn("在故事输入框写下你想续的下一句就好。")
        data["lines"].append(line)
        data["rounds"] += 1
        return Turn("", "curious", data["rounds"] >= data["total"], "story_finished", True)

    def hint(self, data):
        return Turn("可以让刚才的人物遇到一件更奇怪的小事。在故事输入框续一句，脑洞大一点也行。")


GAMES = {}


def game_terms(key, game):
    return {value.strip().casefold() for value in (key, game.name, game.short_name, *game.aliases) if value.strip()}


def game_category(game):
    category = game.category
    if isinstance(category, GameCategory):
        return category
    # Older game modules used the category label directly.
    if isinstance(category, str) and category.strip():
        label = category.strip()
        for built_in in (CASUAL_GAMES, BOARD_GAMES, STORY_GAMES):
            if built_in.label == label:
                return built_in
        return GameCategory(label, label)
    raise ValueError("Invalid game category")


def register_game(key, game):
    """Register a real game before plugin initialization; keys are URL-safe."""
    if not re.fullmatch(r"[a-z][a-z0-9_]*", key) or key in GAMES or not isinstance(game, Game):
        raise ValueError("Invalid or duplicate game registration")
    if not getattr(game, "name", "").strip():
        raise ValueError("A game needs a display name")
    terms = game_terms(key, game)
    if any(terms & game_terms(existing, handler) for existing, handler in GAMES.items()):
        raise ValueError("Game names and aliases must be unique")
    category = game_category(game)
    if not category.key.strip() or not category.label.strip():
        raise ValueError("A category needs a key and a label")
    for handler in GAMES.values():
        existing = game_category(handler)
        if category.key == existing.key and category != existing:
            raise ValueError("Conflicting definitions for the same game category")
    GAMES[key] = game


def game_key(value):
    for key, game in GAMES.items():
        if value.strip().casefold() in game_terms(key, game):
            return key
    return None


def choose_game(enabled, previous="", rng=random):
    choices = [key for key in enabled if key in GAMES]
    choices = [key for key in choices if key != previous] or choices
    return rng.choice(choices) if choices else None


register_game("number", NumberGame())
register_game("rps", RpsGame())
register_game("story", StoryGame())
register_game("gomoku", GomokuGame())
register_game("xiangqi", XiangqiGame())
