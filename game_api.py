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
PUZZLE_GAMES = GameCategory("puzzle", "益智挑战", 25)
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

    def hint(self, data):
        """Default hint for small custom games that have no special strategy."""
        return Turn("这一局暂时没有额外提示，可以继续试试，也可以和伙伴聊聊思路。", generated=True)

    def restart(self, config, rng, previous_view):
        return self.start(config, rng)

    def on_pause(self, data, now):
        """Optional hook called when a playing room is paused at *now*.

        Timed games may use the epoch-seconds timestamp to freeze their clock
        in this room's private ``data``.  The default is a side-effect-free
        no-op; hooks are synchronous, fast and must not touch shared state.
        A game that records state here is expected to override
        :meth:`on_resume` as well and stay compatible with old saves.
        """

    def on_resume(self, data, now):
        """Optional hook called when a paused room returns to playing at *now*.

        The counterpart of :meth:`on_pause`: timed games can exclude the
        paused interval from ``data`` here.  The default is a side-effect-free
        no-op; malformed or repeated notifications must be tolerated.
        """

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
