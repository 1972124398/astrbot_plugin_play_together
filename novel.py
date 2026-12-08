"""Private chapter writing, narration and listening progress."""

import asyncio
import hashlib
import json
import re
import time
from urllib.parse import urlsplit

import aiohttp
from astrbot.api import logger

from .framework import ActionError
from .interop import conversation_key
from .prompts import NOVEL_NARRATOR_SYSTEM
from .interactive_story import bounded_int, writing_options, writing_text
from .state import Novel


NOVEL_PATH = "/api/games/chat/novel"
MAX_TEXT = 6000
NARRATION_STYLES = ("companion", "retell")
WRITE_SYSTEM = """你是一位写连载小说的作者。只输出一个 JSON 对象，字段为 title（书名）、chapter_title（章名）、
text（小说正文）、continuity（为下次续写保留的简短情节和角色线索）。
用用户给出的题材、语言和叙事视角写一章约 800 到 1200 字的小说。续章从 previous_ending 自然接续，
人物、关系、世界观沿用 continuity 和用户原设定，不重复上一章。以场景、动作和对白推动故事。
题目没有另作要求时，参考 story_language 和 story_style。
正文是讲述时使用的原稿，只写小说段落。不要使用 Markdown、声音标签、旁白提示、开场白或章节标题。
章末在完整的句子与场景上收住。continuity 保留角色、矛盾和未解线索，最多 800 字。"""


def split_for_reading(text):
    sections = []
    for paragraph in re.split(r"\n\s*\n", text.strip()):
        paragraph = paragraph.strip()
        while len(paragraph) > 180:
            head = paragraph[:180]
            ends = list(re.finditer(r"[。！？!?；;…][”’」』\"]?|\.(?=\s)|\n", head))
            end = ends[-1].end() if ends and ends[-1].end() >= 60 else 0
            if not end:
                end = max(head.rfind(char) for char in "，、, ") + 1
            end = end if end >= 60 else 180
            sections.append(paragraph[:end].strip())
            paragraph = paragraph[end:].strip()
        if paragraph:
            sections.append(paragraph)
    return sections


def listening_summary(title, chapter):
    end = chapter.last_section + 1 if chapter.last_section >= 0 else chapter.position
    heard = [chapter.heard.get(str(index), {"story": chapter.sections[index]})
             for index in range(max(0, end - 2), end)]
    return {"title": title, "chapter": chapter.chapter, "chapter_title": chapter.chapter_title,
            "listened_sections": chapter.position, "total_sections": len(chapter.sections),
            "last_section": end, "last_heard": "\n".join(item["story"] for item in heard),
            "narrator_asides": [item["aside"] for item in heard if item.get("aside")],
            "listened_at": chapter.listened_at}


def take_for(chapter, index, style, lines):
    data = json.dumps([chapter.chapter_id, index, style, lines], ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()[:20]


def json_object(text):
    return json.loads(re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip()))


class WebNovel:
    def __init__(self, service):
        self.service = service
        self.plugin = service.plugin
        self.writers = {}
        self.narrators = {}
        self.audio = {}

    @property
    def enabled(self):
        return self.plugin.config.get("web_novel_enabled", True)

    def option(self, name):
        value = str(self.plugin.config.get(f"web_novel_{name}") or "").strip()
        return value or (writing_text(self.plugin.config, name) if name == "provider_id" else "")

    def book(self, scope, player):
        return self.plugin.state.novels.get(scope, {}).get(player)

    def context(self, origin, player):
        book = self.book(conversation_key(origin), player) if self.enabled and player else None
        if not book:
            return None
        latest = max((book, *book.chapters.values()), key=lambda chapter: chapter.listened_at)
        summary = listening_summary(book.title, latest) if latest.listened_at else book.previous_listening
        if time.time() - summary.get("listened_at", 0) > 1800:
            return None
        return {name: value for name, value in summary.items() if name != "listened_at"}

    def snapshot(self, book, chapter=None):
        info = {"can_write": bool(self.option("api_base") or self.option("provider_id")), "book": None,
                "personal_narration": self.plugin.config.get("web_novel_personal_narration", True)}
        if book:
            chapter = chapter or book.find_chapter(book.last_played) or book
            chapters = sorted((*book.chapters.values(), book), key=lambda item: item.chapter)
            info["book"] = {"id": chapter.chapter_id, "title": book.title, "chapter": chapter.chapter,
                            "chapter_title": chapter.chapter_title, "sections": chapter.sections,
                            "position": chapter.position, "serial": bool(book.premise), "latest_id": book.chapter_id,
                            "chapters": [{"id": item.chapter_id, "number": item.chapter, "title": item.chapter_title}
                                         for item in chapters]}
        return info

    async def stop(self):
        tasks = [*(task for _, task in self.writers.values()), *self.narrators.values(), *self.audio.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def authenticate(self, request):
        digest, access = self.service.authenticate(request)
        if self.plugin.closing or not self.enabled:
            raise ActionError("小说朗读暂未开放。", 403)
        if not access.player_id:
            raise ActionError("请从个人邀请打开小说朗读。", 403)
        return digest, access, (conversation_key(access.origin), access.player_id)

    async def state(self, request):
        _, _, key = self.authenticate(request)
        book = self.book(*key)
        identifier = request.query.get("chapter")
        chapter = book.find_chapter(identifier) if book and identifier else None
        if identifier and not chapter:
            raise ActionError("没有找到这个章节，请重新打开小说朗读。", 404)
        return self.service.http.json_response(self.snapshot(book, chapter))

    async def action(self, request):
        digest, access, key = self.authenticate(request)
        body = await request.json()
        if not isinstance(body, dict):
            raise ActionError("请刷新小说朗读后再试。", 400)
        action = body.get("action")
        book = self.book(*key)
        if action in ("prepare", "audio", "progress"):
            chapter_id = body.get("book")
            chapter = book.find_chapter(chapter_id) if book and isinstance(chapter_id, str) else None
            if not chapter:
                raise ActionError("已切换章节，请重新打开小说朗读。", 409)
            return await self.read(digest, access, key, book, chapter, body)
        if action not in ("write", "paste", "continue", "append"):
            raise ActionError("没有找到这项小说操作。", 400)
        identifier = body.get("id")
        if not isinstance(identifier, str) or not 1 <= len(identifier) <= 128:
            raise ActionError("请刷新小说朗读后再试。", 400)
        if book and book.find_chapter(identifier):
            return self.service.http.json_response(self.snapshot(book, book))
        pending = self.writers.get(key)
        if pending:
            pending_id, task = pending
            if pending_id != identifier:
                raise ActionError("这一章正在准备，请稍候。", 409)
            saved = await asyncio.shield(task)
            return self.service.http.json_response(self.snapshot(saved, saved))
        if body.get("book") != (book.chapter_id if book else None):
            raise ActionError("已切换章节，请重新打开小说朗读。", 409)
        text, title = body.get("text", ""), body.get("title", "")
        if not isinstance(text, str) or not isinstance(title, str) or len(title) > 80:
            raise ActionError("请检查书名和正文。", 400)
        text, title = text.strip(), title.strip()
        if action == "continue" and (not book or not book.premise or book.position < len(book.sections)):
            raise ActionError("听完这一章后可以接着写下一章。", 409)
        if action == "append" and (not book or book.premise):
            raise ActionError("先打开一本从原文建立的小说，再添加章节。", 409)
        if action in ("paste", "append") and not 1 <= len(text) <= MAX_TEXT:
            raise ActionError("请粘贴 1 到 6000 字的原文。", 400)
        if action == "write" and not 1 <= len(text) <= 1200:
            raise ActionError("请用 1200 字以内描述想听的题材。", 400)

        async def update():
            if action == "paste":
                new = Novel(identifier, "正文", split_for_reading(text), title=title or "原文朗读")
            elif action == "append":
                new = book.next_chapter(identifier, title or "正文", split_for_reading(text))
            else:
                new = await self.write(identifier, text, book if action == "continue" else None)
            if (self.plugin.state.accesses.get(digest) is not access or self.plugin.closing
                    or not self.enabled or self.book(*key) is not book):
                raise ActionError("小说朗读已切换，请从当前进度继续。", 409)
            self.plugin.state.novels.setdefault(key[0], {})[key[1]] = new
            await self.plugin.persist()
            return new

        task = asyncio.create_task(update(), name="play-together-write-chapter")
        self.writers[key] = (identifier, task)
        task.add_done_callback(lambda done: self.writer_done(key, done))
        saved = await asyncio.shield(task)
        return self.service.http.json_response(self.snapshot(saved, saved))

    def writer_done(self, key, task):
        self.writers.pop(key, None)
        if not task.cancelled():
            task.exception()

    async def read(self, digest, access, key, book, chapter, body):
        index = body.get("section")
        if type(index) is not int or not 0 <= index < len(chapter.sections):
            raise ActionError("没有找到这个段落。", 400)
        if index > chapter.position + 1:
            raise ActionError("请先接上上一段的朗读进度。", 409)
        style = body.get("style", "original")
        if style not in ("original", *NARRATION_STYLES):
            raise ActionError("没有找到这种讲法。", 400)
        if body["action"] == "prepare":
            prepared = await self.prepare(digest, access, key, book, chapter, index, style)
            return self.service.http.json_response(prepared)
        lines = self.lines(chapter, index, style)
        take = take_for(chapter, index, style, lines) if lines else None
        if not take or body.get("take", take if style == "original" else "") != take:
            raise ActionError("讲述版本已变化，请重新播放这一段。", 409)
        if body["action"] == "progress":
            if index > chapter.position:
                raise ActionError("请先接上上一段的朗读进度。", 409)
            chapter.position = max(chapter.position, index + 1)
            chapter.listened_at = time.time()
            chapter.last_section = index
            chapter.heard[str(index)] = lines
            book.last_played = chapter.chapter_id
            await self.plugin.persist()
            return self.service.http.json_response({"position": chapter.position})
        audio_key = (*key, chapter.chapter_id, take)
        task = self.audio.get(audio_key)
        if task is None:
            if sum(item[:2] == key for item in self.audio) >= 2:
                raise ActionError("前一段还在准备，请稍等。", 409)

            async def synthesize():
                try:
                    spoken = "\n\n".join(part for part in (lines["story"], lines["aside"]) if part)
                    return await self.service.voice.synthesize(access.origin, spoken)
                except ActionError:
                    raise
                except Exception as error:
                    logger.info("Play Together novel narration failed (%s)", type(error).__name__)
                    raise ActionError("这一段语音暂时没接上，可以重新播放。", 503) from None

            task = asyncio.create_task(synthesize(), name="play-together-novel-audio")
            self.audio[audio_key] = task
            task.add_done_callback(lambda done: self.task_done(self.audio, audio_key, done))
        data, content_type = await asyncio.shield(task)
        current = self.book(*key)
        if (self.plugin.state.accesses.get(digest) is not access or not current
                or not current.find_chapter(chapter.chapter_id) or not self.enabled):
            raise ActionError("小说朗读已切换，请从当前进度继续。", 409)
        return self.service.http.Response(body=data, content_type=content_type)

    def task_done(self, storage, key, task):
        storage.pop(key, None)
        if not task.cancelled():
            task.exception()

    @staticmethod
    def lines(chapter, index, style):
        if style == "original":
            return {"story": chapter.sections[index], "aside": ""}
        return chapter.narrations.get(str(index), {}).get(style)

    async def prepare(self, digest, access, key, book, chapter, index, style):
        fallback = False
        if style != "original" and not self.plugin.config.get("web_novel_personal_narration", True):
            style = "original"
        lines = self.lines(chapter, index, style)
        if lines is None:
            work_key = (*key, chapter.chapter_id, index, style)
            task = self.narrators.get(work_key)
            if task is None:
                if sum(item[:2] == key for item in self.narrators) >= 2:
                    raise ActionError("伙伴还在准备上一段，请稍等。", 409)

                async def generate():
                    narrated = await self.narrate(access, book, chapter, index, style)
                    active = self.book(*key)
                    saved = active.find_chapter(chapter.chapter_id) if active else None
                    if narrated is not None and saved and self.enabled and not self.plugin.closing:
                        saved.narrations.setdefault(str(index), {})[style] = narrated
                        self.plugin.changed()
                    return narrated

                task = asyncio.create_task(generate(), name="play-together-narrator")
                self.narrators[work_key] = task
                task.add_done_callback(lambda done: self.task_done(self.narrators, work_key, done))
            lines = await asyncio.shield(task)
            current = self.book(*key)
            if (self.plugin.state.accesses.get(digest) is not access or not self.enabled
                    or not current or not current.find_chapter(chapter.chapter_id)):
                raise ActionError("小说朗读已切换，请从当前进度继续。", 409)
            if lines is None:
                style, fallback = "original", True
                lines = self.lines(chapter, index, style)
        return {**lines, "style": style, "take": take_for(chapter, index, style, lines), "fallback": fallback}

    async def narrate(self, access, book, chapter, index, style):
        try:
            async with asyncio.timeout(12):
                view = await self.plugin.runtime.view(access.origin, access.player_id, access.player_name,
                                                      use_chat_provider=True)
                previous = [chapter.heard.get(str(i)) or self.lines(chapter, i, style)
                            or self.lines(chapter, i, "original") for i in range(max(0, index - 2), index)]
                data = {"title": book.title, "chapter": chapter.chapter_title, "passage": chapter.sections[index],
                        "section": index + 1, "style": style, "previous_narration": previous,
                        "narration_preferences": self.option("narration_preferences")[:800],
                        "recent_chat": self.plugin.dialogue(access.origin, access.player_id)[-10:]}
                raw = await self.plugin.runtime.generate(view, NOVEL_NARRATOR_SYSTEM, data)
            result = json_object(raw)
            story, aside = result["story"].strip(), result.get("aside", "").strip()
            if not 1 <= len(story) <= 420 or len(aside) > 65 or any(mark in story + aside for mark in ("```", "<")):
                raise ValueError("Invalid narration")
            return {"story": story, "aside": aside}
        except Exception as error:
            logger.info("Play Together used the original passage (%s)", type(error).__name__)
            return None

    async def write(self, identifier, premise, previous):
        config = self.plugin.config
        payload = {"premise": previous.premise if previous else premise, "chapter": previous.chapter + 1 if previous else 1,
                   "story_language": writing_text(config, "language", 80), "story_style": writing_text(config, "style")}
        if previous:
            payload.update(title=previous.title, continuity=previous.continuity, previous_ending="\n".join(previous.sections[-4:]))
        prompt = json.dumps(payload, ensure_ascii=False)
        try:
            async with asyncio.timeout(bounded_int(writing_options(config).get("timeout_seconds"), 75, 10, 120)):
                raw = await self.generate(prompt)
            result = json_object(raw)
            title, chapter_title, text, continuity = (result[key].strip() for key in ("title", "chapter_title", "text", "continuity"))
            if not text or len(text) > MAX_TEXT or not title or not chapter_title:
                raise ValueError("Invalid chapter")
        except ActionError:
            raise
        except Exception as error:
            logger.info("Play Together chapter writing failed (%s)", type(error).__name__)
            raise ActionError("写作模型没有返回可朗读的章节，可以稍后重试。", 503) from None
        sections = split_for_reading(text)
        if previous:
            return previous.next_chapter(identifier, chapter_title[:80], sections, continuity=continuity[:1200])
        return Novel(identifier, chapter_title[:80], sections, title=title[:80], premise=premise, continuity=continuity[:1200])

    async def generate(self, prompt):
        base, provider = self.option("api_base"), self.option("provider_id")
        if not base:
            if not provider:
                raise ActionError("请在插件配置里选择专用的小说写作模型或填写写作 API。", 409)
            result = await self.plugin.context.llm_generate(chat_provider_id=provider, prompt=prompt, system_prompt=WRITE_SYSTEM)
            return result.completion_text
        model = self.option("model")
        parsed = urlsplit(base)
        if (not model or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
                or parsed.scheme not in {"http", "https"}):
            raise ActionError("请检查小说写作 API 的 HTTP(S) 地址与模型 ID。", 409)
        endpoint = base.rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint += "/chat/completions"
        key = self.option("api_key")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        messages = [{"role": "system", "content": WRITE_SYSTEM}, {"role": "user", "content": prompt}]
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=70)) as session:
            async with session.post(endpoint, headers=headers, allow_redirects=False,
                                    json={"model": model, "messages": messages, "stream": False}) as response:
                if response.status != 200:
                    raise ActionError(f"写作 API 返回 HTTP {response.status}，请检查模型与密钥。", 502)
                data = bytearray()
                async for chunk in response.content.iter_chunked(16384):
                    data.extend(chunk)
                    if len(data) > 256 * 1024:
                        raise ValueError("Chapter response too large")
        return json.loads(data)["choices"][0]["message"]["content"]
