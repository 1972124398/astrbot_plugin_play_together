"""Small game contract for the web room and its AI participant.

Only ``public`` and ``controls`` cross the client/model boundary. Rule state is
private, including while an AI decision is being generated.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class GameCategory:
    key: str
    label: str
    order: int = 100


CASUAL_GAMES = GameCategory("casual", "轻松互动", 10)
BOARD_GAMES = GameCategory("board", "棋类对弈", 20)
STORY_GAMES = GameCategory("story", "故事创作", 30)


@dataclass
class Turn:
    facts: str
    feeling: str = "playful"
    finished: bool = False
    outcome: str = ""
    story: bool = False
    generated: bool = False
    companion_line: str = ""


class Game:
    aliases = ()
    short_name = ""
    description = "一起玩一小会儿。"
    icon = "✦"
    web_script = ""
    category = CASUAL_GAMES
    duration = "2–5 分钟"
    companion_speech = False
    quick_messages = ()
    player_roles = {"human": "用户玩家", "ai": "你，AI伙伴"}

    def public(self, data, viewer="human"):
        """Explicit allowlist; never return the private rule dictionary here."""
        return {}

    def controls(self, data):
        return {"type": "text", "placeholder": "输入这一步的操作", "submit": "出招"}

    def instructions(self, data):
        return self.description

    def scene_details(self, view):
        """Optionally derive committed facts for conversation from a public view."""
        return None

    def describe_action(self, data, text):
        """Human-readable activity for the shared conversation, e.g. board moves."""
        return text

    def concede(self, data):
        return Turn("这局先放在这里，下次再一起玩。", "relaxed", True, "stopped")

    def restart(self, config, rng, previous_view):
        return self.start(config, rng)

    async def prepare_start(self, data, job, speak):
        """Optional AI initiative before the opening (e.g. a story seed)."""

    async def complete(self, data, turn, job, speak):
        """Optional rule/LLM/hybrid AI action. Mutate only this turn's copy."""
        return turn

    def ai_delay(self, data):
        """Seconds until an autonomous AI action, or None while awaiting a human."""
        return None

    async def ai_turn(self, data, rng, speak):
        """Games with autonomous turns override this together with ai_delay."""
        raise ValueError("这个游戏正在等你出招。")
