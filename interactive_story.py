"""Chapter-based stories and roleplay using the shared game action queue."""

import json

from .game_api import STORY_GAMES, Game, Turn

CHAPTER_SYSTEM = """你在写一部互动小说。只返回一个 JSON 对象，字段为 title（本章标题）、text（正文）、
continuity（供下一章使用的人物、地点、物件和未解决线索摘要，1200 字以内）、
choices（恰好三个互不重复、指向不同后续情节的简短行动）。
根据给定 premise、最近章节、continuity 和本次 action 续写，只写本章，篇幅参考 chapter_chars。
根据 story_language 和 story_style 写作，用户在题目里明确的语言和风格优先。
角色扮演时，用户控制的角色是 role。叙述其已选行动的结果，由你扮演其他人物与场景。
不要替用户角色说未选的台词，也不要擅自替其作重大决定。三个选项用行动短句，不加序号或解释。
closing 为真时结清当前主要线索，choices 返回空数组。正文不要重复列出选项。"""

INTERACTIVE_STORIES = {"serial_story", "roleplay"}
DEFAULT_CHOICES = ("循着线索继续调查", "先找知情的人商量", "换一条路观察动静")


def writing_options(config):
    options = config.get("writing")
    return options if isinstance(options, dict) else {}


def writing_text(config, key, limit=1500):
    return str(writing_options(config).get(key) or "").strip()[:limit]


def bounded_int(value, default, lower, upper):
    if type(value) is not int:
        return default
    return min(upper, max(lower, value))


def parse_object(text):
    try:
        text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
        value = json.loads(text)
        return value if isinstance(value, dict) else {}
    except (ValueError, RecursionError):
        return {}


def trim(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


class SerialStoryGame(Game):
    category = STORY_GAMES
    name = "长篇故事"
    aliases = ("长篇", "互动小说", "长篇续写")
    description = "分章创作，点击选项或写下自己的行动，故事可以随时暂停再接。"
    icon = "▤"
    web_script = "games/interactive-story.js"
    duration = "分章续写"
    mode = "serial"
    default_premise = "一间只在雨夜开门的书店里，有一封写给主角的信。"

    def start(self, config, rng):
        options = writing_options(config)
        return {"premise": "", "role": "", "choices_only": True, "chapters": [], "choices": [],
                "default_premise": config.get("story_premise") or self.default_premise,
                "limit": bounded_int(options.get("chapter_limit"), 48, 10, 100),
                "chapter_chars": bounded_int(options.get("chapter_chars"), 600, 200, 1600),
                "continuity": ""}

    def public(self, data, viewer="human"):
        return {"mode": self.mode, "premise": data["premise"], "role": data["role"],
                "choices_only": data["choices_only"], "chapters": data["chapters"],
                "choices": data["choices"], "chapter_limit": data["limit"]}

    def scene_details(self, view):
        chapters = view.get("chapters", [])
        if not chapters:
            return None
        return {"chapter": len(chapters), "title": chapters[-1]["title"], "recent": chapters[-1]["text"][-500:]}

    def controls(self, data):
        return {"type": "custom", "concede_label": "写一个结局" if data["chapters"] else "收起故事",
                "again_label": "开始新故事"}

    def opening(self, data):
        return Turn("选一个故事题目和互动方式，再开始第一章。", generated=True)

    def hint(self, data):
        return Turn("点选章末行动就能续写。想回看前文，可以用章节目录。", generated=True)

    def concede(self, data):
        if not data["chapters"]:
            return Turn("这个故事先留到下次。", finished=True, outcome="stopped", generated=True)
        return Turn("", finished=True, outcome="story_finished", story=True)

    def describe_action(self, data, text):
        action = parse_object(text)
        index = action.get("choice")
        if type(index) is int and 0 <= index < len(data["choices"]):
            return data["choices"][index]
        return trim(action.get("text"), 400) or "开始写第一章"

    def advance(self, data, text, rng):
        action = parse_object(text)
        if not data["chapters"]:
            if action.get("start") is not True:
                return self.opening(data)
            data["premise"] = trim(action.get("premise"), 500) or data.get("default_premise", self.default_premise)
            data["role"] = (trim(action.get("role"), 100) or "故事的主角") if self.mode == "roleplay" else ""
            data["choices_only"] = action.get("input") != "mixed"
        else:
            index = action.get("choice")
            valid_choice = type(index) is int and 0 <= index < len(data["choices"])
            if not valid_choice and (data["choices_only"] or not trim(action.get("text"), 400)):
                return self.hint(data)
        finished = len(data["chapters"]) + 1 >= data["limit"]
        return Turn("", finished=finished, outcome="story_finished" if finished else "", story=True)

    async def complete(self, data, turn, job, speak):
        if not turn.story:
            return turn
        chapter = len(data["chapters"]) + 1
        first = chapter == 1
        action = "" if first or job["kind"] == "concede" else self.describe_action(data, job["text"])
        payload = {"mode": self.mode, "premise": data["premise"], "role": data["role"], "chapter": chapter,
                   "chapter_chars": data["chapter_chars"], "closing": turn.finished, "action": action,
                   "continuity": data["continuity"], "recent_chapters": data["chapters"][-2:]}
        raw = await speak(CHAPTER_SYSTEM, payload)
        result = parse_object(raw)
        title = trim(result.get("title"), 70) or ("尾声" if turn.finished else f"第 {chapter} 章")
        text = trim(result.get("text"), 2200)
        if not result and not raw.lstrip().startswith(("{", "```")):
            text = trim(raw, 2200)
        if not text:
            if first:
                text = f"{data['premise']} 一切看起来和平时一样，直到有人走近，低声问你是否也注意到了刚才的异常。"
            elif turn.finished:
                text = "线索逐一拼上了最后一块。你把这一段经历记下来，和同行的人道别。离开时，窗外已经亮了。"
            else:
                text = f"你决定{action.rstrip('。！？')}。这一回，原本没注意到的细节变得清楚了。刚才见过的人留下一句话，约你天亮前再碰面。"
        choices = result.get("choices")
        choices = [trim(value, 80) for value in choices[:8]] if isinstance(choices, list) else []
        data["choices"] = [] if turn.finished else list(dict.fromkeys(filter(None, choices + list(DEFAULT_CHOICES))))[:3]
        data["continuity"] = trim(result.get("continuity"), 1200) or data["continuity"]
        data["chapters"].append({"title": title, "text": text})
        turn.generated = True
        turn.facts = "故事写到结局了。" if turn.finished else f"第 {chapter} 章《{title}》写好了。"
        return turn


class RoleplayGame(SerialStoryGame):
    name = "角色扮演"
    aliases = ("扮演", "剧情扮演", "roleplay story")
    description = "定好自己的角色，由伙伴扮演其他人物。每章选一个行动，就能推进剧情。"
    icon = "◈"
    mode = "roleplay"
    default_premise = "午夜的站台没有列车时刻表，售票员却递来一张写着你名字的车票。"
