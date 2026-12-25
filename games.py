"""Web games. Each game owns its rules, public turn facts and AI behavior."""

import random
import re

from .board_games import GomokuGame
from .battleship import BattleshipGame
from .blackjack import BlackjackGame
from .bomb_game import NumberBombGame
from .checkers import CheckersGame
from .connect_four import ConnectFourGame
from .divination import ThreeCoinGame
from .dots_boxes import DotsBoxesGame
from .game_api import BOARD_GAMES, CASUAL_GAMES, STORY_GAMES, Game, GameCategory, Turn
from .interactive_story import RoleplayGame, SerialStoryGame
from .idiom_wordle import IdiomWordleGame
from .jungle_chess import JungleChessGame
from .link_game import LinkMatchGame
from .memory_duel import MemoryDuelGame
from .memory_game import MemoryMatchGame
from .mastermind import MastermindGame
from .merge_game import Merge2048Game
from .minesweeper import MinesweeperGame
from .nonogram import NonogramGame
from .hanoi import HanoiGame
from .prompts import STORY_OPEN_SYSTEM, STORY_SYSTEM
from .reversi import ReversiGame
from .slide_puzzle import SlidePuzzleGame
from .sokoban import SokobanGame
from .sudoku import SudokuGame
from .tarot import TarotGame
from .ultimate_ttt import UltimateTttGame
from .nine_morris import NineMorrisGame
from .twentyfour import TwentyFourGame
from .word_games import IdiomChain, IdiomPicture
from .xiangqi import XiangqiGame

PUZZLE_KEYS = ("merge_2048", "memory_match")
EXPANSION_KEYS = ("minesweeper", "connect_four")
SOKOBAN_KEYS = ("sokoban",)
REVERSI_KEYS = ("reversi",)
SLIDE_KEYS = ("slide_puzzle",)
TWENTYFOUR_KEYS = ("twentyfour",)
SUDOKU_KEYS = ("sudoku",)
LINK_KEYS = ("link_match",)
JUNGLE_KEYS = ("jungle_chess",)
BLACKJACK_KEYS = ("blackjack",)
HANOI_KEYS = ("hanoi",)
NUMBER_BOMB_KEYS = ("number_bomb",)
MEMORY_DUEL_KEYS = ("memory_duel",)
DOTS_BOXES_KEYS = ("dots_boxes",)
IDIOM_WORDLE_KEYS = ("idiom_wordle",)
NONOGRAM_KEYS = ("nonogram",)
CHECKERS_KEYS = ("checkers",)
BATTLESHIP_KEYS = ("battleship",)
MASTERMIND_KEYS = ("mastermind",)
ULTIMATE_TTT_KEYS = ("ultimate_ttt",)
NINE_MORRIS_KEYS = ("nine_morris",)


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
        if job.get("story_line") or data.get("authored_starter"):
            data["lines"][0] = job.get("story_line") or data["lines"][0]
            return
        data["lines"][0] = await speak(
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
        starters = config.get("story_starters")
        return {"lines": [rng.choice(starters or STARTERS)], "rounds": 0, "total": int(config.get("story_rounds", 4)),
                "authored_starter": bool(starters)}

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


def game_key(value, registry=GAMES):
    for key, game in registry.items():
        if value.strip().casefold() in game_terms(key, game):
            return key
    return None


def choose_game(enabled, previous="", rng=random, *, registry=GAMES):
    choices = [key for key in enabled if key in registry]
    choices = [key for key in choices if key != previous] or choices
    return rng.choice(choices) if choices else None


register_game("number", NumberGame())
register_game("idiom_chain", IdiomChain())
register_game("idiom_picture", IdiomPicture())
register_game("story", StoryGame())
register_game("serial_story", SerialStoryGame())
register_game("roleplay", RoleplayGame())
register_game("merge_2048", Merge2048Game())
register_game("memory_match", MemoryMatchGame())
register_game("minesweeper", MinesweeperGame())
register_game("sokoban", SokobanGame())
register_game("slide_puzzle", SlidePuzzleGame())
register_game("twentyfour", TwentyFourGame())
register_game("sudoku", SudokuGame())
register_game("link_match", LinkMatchGame())
register_game("jungle_chess", JungleChessGame())
register_game("gomoku", GomokuGame())
register_game("xiangqi", XiangqiGame())
register_game("connect_four", ConnectFourGame())
register_game("reversi", ReversiGame())
register_game("coin_cast", ThreeCoinGame())
register_game("fortune", TarotGame())
register_game("blackjack", BlackjackGame())
register_game("hanoi", HanoiGame())
register_game("number_bomb", NumberBombGame())
register_game("memory_duel", MemoryDuelGame())
register_game("dots_boxes", DotsBoxesGame())
register_game("idiom_wordle", IdiomWordleGame())
register_game("nonogram", NonogramGame())
register_game("checkers", CheckersGame())
register_game("battleship", BattleshipGame())
register_game("mastermind", MastermindGame())
register_game("ultimate_ttt", UltimateTttGame())
register_game("nine_morris", NineMorrisGame())
