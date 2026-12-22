"""Browser games run their own rules and use the room for saved checkpoints."""

import json

from .game_api import Game, Turn
from .studio_games import STUDIO_CATEGORY, fields, text

WEB_RENDERER = "games/workshop-web.js"
MAX_CHECKPOINT_DEPTH = 32


def checkpoint_depth_ok(value, limit=MAX_CHECKPOINT_DEPTH):
    """Reject nested checkpoints before they can exhaust Python's recursion limit."""
    stack = [(value, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > limit:
            return False
        if isinstance(node, dict):
            stack.extend((child, depth + 1) for child in node.values())
        elif isinstance(node, list):
            stack.extend((child, depth + 1) for child in node)
    return True


def validate_browser_game(definition):
    fields(definition, ("name", "description", "html", "script"), ("icon", "duration"))
    for name, value in definition.items():
        if name in {"html", "script"}:
            if not isinstance(value, str):
                raise TypeError(f"{name} 需要文本")
            definition[name] = value.encode("utf-8", errors="replace").decode("utf-8")
        else:
            definition[name] = text(value)
    if not definition["html"].strip() and not definition["script"].strip():
        raise ValueError("请提交能在浏览器打开的游戏内容")
    return "网页作品已接收，试玩时检查开局、主要操作、保存及完成流程。"


class BrowserGame(Game):
    category = STUDIO_CATEGORY
    web_script = WEB_RENDERER

    def __init__(self, definition, version):
        self.definition = definition
        self.version = version
        self.name = definition["name"]
        self.description = definition["description"]
        self.icon = definition.get("icon", "◇")
        self.duration = definition.get("duration", "随时可玩")

    def start(self, config, rng):
        return {"workshop_web": self.definition, "version": self.version, "checkpoint": None}

    def public(self, data, viewer="human"):
        return {"workshop_checkpoint": data["checkpoint"], "edition": data["version"], "game_name": self.name}

    def controls(self, data):
        return {"type": "custom", "hint": False}

    def opening(self, data):
        return Turn(self.name, generated=True)

    def describe_action(self, data, text):
        return ""

    def advance(self, data, value, rng):
        event = json.loads(value)
        if not isinstance(event, dict) or "state" not in event:
            raise ValueError("网页游戏没有提交进度")
        state = event["state"]
        if not checkpoint_depth_ok(state):
            raise ValueError("网页游戏检查点嵌套过深")
        json.dumps(state, ensure_ascii=False, allow_nan=False).encode("utf-8")
        data["checkpoint"] = state
        done = event.get("finished") is True
        outcome = event.get("outcome")
        if outcome not in ("user_won", "bot_won", "draw"):
            outcome = "web_finished"
        message = event.get("message")
        line = message.strip()[:500].encode("utf-8", errors="replace").decode() if isinstance(message, str) else ""
        return Turn((line or "这局结束了。") if done else "", finished=done,
                    outcome=outcome if done else "", generated=True)
