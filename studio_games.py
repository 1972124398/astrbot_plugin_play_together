"""Validated, data-driven games authored by the workshop."""

import json
import re
from copy import deepcopy

from .game_api import Game, GameCategory, Turn

STUDIO_CATEGORY = GameCategory("studio", "工坊新作", 40)
KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
BUILTIN_OPTIONS = {
    "number": {"upper": (1, 999), "attempts": (1, None)},
    "story": {"rounds": (1, None), "starters": "list"},
    "serial_story": {"premise": "text", "chapter_limit": (10, 100), "chapter_chars": (200, 1600)},
    "roleplay": {"premise": "text", "chapter_limit": (10, 100), "chapter_chars": (200, 1600)},
}


def fields(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() <= set(required) | set(optional):
        raise ValueError("字段不符合规格，必需 " + "、".join(required) + "，可选 " + "、".join(optional))


def text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("需要填写文本")
    return value.strip().encode("utf-8", errors="replace").decode("utf-8")


def integer(value, low=None, high=None):
    if type(value) is not int:
        raise ValueError("数值须为整数")
    if low is not None and value < low:
        raise ValueError(f"数值至少为 {low}")
    if high is not None and value > high:
        raise ValueError(f"数值最多为 {high}")
    return value


def entries(value):
    if not isinstance(value, list):
        raise TypeError("需要填写列表")
    return value


def identifier(value):
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise ValueError("标识须以小写字母开头，最多 32 位小写字母、数字或下划线")
    return value


def available(node, stats):
    return [choice for choice in node.get("choices", ())
            if all(stats[key] >= floor for key, floor in choice.get("requires", {}).items())]


def initial_stats(definition):
    return {key: stat["initial"] for key, stat in definition.get("stats", {}).items()}


def apply_choice(choice, stats, limits):
    values = {}
    for key, current in stats.items():
        value = max(0, current + choice.get("effects", {}).get(key, 0))
        maximum = limits.get(key)
        values[key] = min(value, maximum) if maximum is not None else value
    return values


def validate_adventure(definition):
    fields(definition, ("name", "description", "start", "nodes"), ("stats", "icon", "duration"))
    for field in ("name", "description", "icon", "duration"):
        if field in definition:
            definition[field] = text(definition[field])
    stats = definition.get("stats", {})
    if not isinstance(stats, dict):
        raise TypeError("资源须按标识填入对象")
    for stat in stats.values():
        fields(stat, ("label", "initial"), ("max",))
        stat["label"] = text(stat["label"])
        if "max" in stat:
            integer(stat["max"], 0)
        integer(stat["initial"], 0, stat.get("max"))

    nodes, start = definition["nodes"], definition["start"]
    if not isinstance(nodes, dict) or not isinstance(start, str) or start not in nodes:
        raise ValueError("开场场景缺失")
    endings = 0
    for key, node in nodes.items():
        fields(node, ("title", "text"), ("choices", "ending", "hint"))
        for field in ("title", "text", "hint"):
            if field in node:
                node[field] = text(node[field])
        if node.get("ending") is not None:
            if node["ending"] not in ("win", "loss", "end"):
                raise ValueError(f"{key} 的结局须为 win、loss 或 end")
            endings += 1
        choices = entries(node.get("choices", []))
        if bool(choices) == bool(node.get("ending")):
            raise ValueError(f"{key} 须提供行动选项或设为结局")
        for choice in choices:
            fields(choice, ("label", "to"), ("requires", "effects", "reply"))
            choice["label"] = text(choice["label"])
            if not isinstance(choice["to"], str) or choice["to"] not in nodes:
                raise ValueError(f"{key} 的选项指向缺失场景")
            if "reply" in choice:
                choice["reply"] = text(choice["reply"])
            for field in ("requires", "effects"):
                values = choice.get(field, {})
                if not isinstance(values, dict) or not values.keys() <= stats.keys():
                    raise ValueError(f"{key} 的选项使用了未声明的资源")
                for value in values.values():
                    integer(value)
    if not available(nodes[start], initial_stats(definition)):
        raise ValueError("开场需要可用行动")
    return f"{len(nodes)} 个场景，{endings} 个已声明结局。请试玩资源不足时的路线和循环出口。"


def validate_tuning(key, definition):
    fields(definition, (), ("description", "quick_messages", "settings"))
    if not definition:
        raise ValueError("至少提交一个改动")
    if "description" in definition:
        definition["description"] = text(definition["description"])
    if "quick_messages" in definition:
        for item in entries(definition["quick_messages"]):
            fields(item, ("label", "message"))
            item["label"] = text(item["label"])
            item["message"] = text(item["message"])
    settings = definition.get("settings", {})
    supported = BUILTIN_OPTIONS.get(key, {})
    if not isinstance(settings, dict) or not settings.keys() <= supported.keys():
        raise ValueError("该内置玩法可调整的参数：" + ("、".join(supported) or "无"))
    for name, value in settings.items():
        rule = supported[name]
        if rule == "list":
            settings[name] = [text(item) for item in entries(value)]
        elif rule == "text":
            settings[name] = text(value)
        else:
            integer(value, *rule)
    return "内置玩法配置通过校验"


class Adventure(Game):
    category = STUDIO_CATEGORY
    web_script = "games/adventure.js"

    def __init__(self, definition, version, *, legacy_resources=False):
        self.definition = definition
        self.version = version
        self.legacy_resources = legacy_resources
        self.name = definition["name"]
        self.description = definition["description"]
        self.icon = definition.get("icon", "◇")
        self.duration = definition.get("duration", "3–8 分钟")

    def start(self, config, rng):
        definition = deepcopy(self.definition)
        limits = {key: stat.get("max", 9 if self.legacy_resources else None)
                  for key, stat in definition.get("stats", {}).items()}
        return {"definition": definition, "version": self.version, "node": definition["start"],
                "stats": initial_stats(definition), "limits": limits, "note": ""}

    def node(self, data):
        return data["definition"]["nodes"][data["node"]]

    def choices(self, data):
        return available(self.node(data), data["stats"])

    def public(self, data, viewer="human"):
        node = self.node(data)
        specs = data["definition"].get("stats", {})
        return {"title": node["title"], "text": node["text"], "note": data["note"], "hint": data.get("hint", ""),
                "stats": [{"label": specs[key]["label"], "value": value} for key, value in data["stats"].items()],
                "ending": node.get("ending", ""), "edition": data["version"],
                "game_name": data["definition"]["name"]}

    def controls(self, data):
        return {"type": "choices", "choices": [{"value": str(index), "label": choice["label"]}
                                               for index, choice in enumerate(self.choices(data))]}

    def describe_action(self, data, value):
        choices = self.choices(data)
        return choices[int(value)]["label"] if value in {str(i) for i in range(len(choices))} else "选择行动"

    def opening(self, data):
        return Turn(self.node(data)["title"], generated=True)

    def advance(self, data, value, rng):
        choices = self.choices(data)
        if value not in {str(i) for i in range(len(choices))}:
            return Turn("请选择当前场景里可用的行动。", generated=True)
        choice = choices[int(value)]
        limits = data.get("limits")
        if limits is None:
            limits = dict.fromkeys(data["stats"], 9)  # games opened before resource limits were configurable
        data["stats"] = apply_choice(choice, data["stats"], limits)
        data.pop("hint", None)
        data["node"], data["note"] = choice["to"], choice.get("reply", "")
        node = self.node(data)
        outcome = {"win": "user_won", "loss": "adventure_loss", "end": "adventure_end"}.get(node.get("ending"), "")
        if not outcome and not self.choices(data):
            outcome = "adventure_end"
            data["note"] = (data["note"] + "\n" if data["note"] else "") + "这条路线已走到尽头。"
        return Turn(data["note"] or node["title"], finished=bool(outcome), outcome=outcome, generated=True)

    def hint(self, data):
        data["hint"] = self.node(data).get("hint") or "看看当前的线索和资源，再挑一个行动。"
        return Turn(data["hint"], generated=True)


def parse_definition(raw):
    if not isinstance(raw, str) or len(raw) > 160000:
        raise ValueError("定义最多 160,000 字")
    return json.loads(raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```"))


def validate_definition(key, definition, builtins, previous=None):
    if isinstance(definition, dict) and ("html" in definition or "script" in definition):
        from .browser_game import validate_browser_game

        summary = validate_browser_game(definition)
    elif key in builtins:
        summary = validate_tuning(key, definition)
        if previous and "html" not in previous:
            changes = definition
            definition = {**previous, **changes}
            if "settings" in changes:
                definition["settings"] = {**previous.get("settings", {}), **changes["settings"]}
    else:
        summary = validate_adventure(definition)
    return definition, summary
