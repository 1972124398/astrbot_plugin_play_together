"""Private chapter writing, narration and listening progress."""

import asyncio
import json
import re
import time
from urllib.parse import urlsplit

import aiohttp
from astrbot.api import logger

from .framework import ActionError
from .interop import conversation_key
from .state import Novel


NOVEL_PATH = "/api/games/chat/novel"
MAX_TEXT = 6000
WRITE_SYSTEM = """你是一位写连载小说的作者。只输出一个 JSON 对象，字段为 title（书名）、chapter_title（章名）、
text（小说正文）、continuity（为下次续写保留的简短情节和角色线索）。
用用户给出的题材、语言和叙事视角写一章约 800 到 1200 字的小说。续章从 previous_ending 自然接续，
人物、关系、世界观沿用 continuity 和用户原设定，不重复上一章。以场景、动作和对白推动故事。
正文将由语音合成原样朗读，只写小说段落。不要使用 Markdown、声音标签、旁白提示、开场白或章节标题。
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
    return {"title": title, "chapter": chapter.chapter, "chapter_title": chapter.chapter_title,
            "listened_sections": chapter.position, "total_sections": len(chapter.sections),
            "last_section": end, "last_heard": "\n".join(chapter.sections[max(0, end - 2):end]),
            "listened_at": chapter.listened_at}


class WebNovel:
    def __init__(self, service):
        self.service = service
        self.plugin = service.plugin
        self.writers = {}
        self.audio = {}

    @property
    def enabled(self):
        return self.plugin.config.get("web_novel_enabled", True)

    def option(self, name):
        return str(self.plugin.config.get(f"web_novel_{name}") or "").strip()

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
        info = {"can_write": bool(self.option("api_base") or self.option("provider_id")), "book": None}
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
        tasks = [*(task for _, task in self.writers.values()), *self.audio.values()]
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
        if action in ("audio", "progress"):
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
        if body["action"] == "progress":
            if index > chapter.position:
                raise ActionError("请先接上上一段的朗读进度。", 409)
            chapter.position = max(chapter.position, index + 1)
            chapter.listened_at = time.time()
            chapter.last_section = index
            book.last_played = chapter.chapter_id
            await self.plugin.persist()
            return self.service.http.json_response({"position": chapter.position})
        audio_key = (*key, chapter.chapter_id, index)
        task = self.audio.get(audio_key)
        if task is None:
            if sum(item[:2] == key for item in self.audio) >= 2:
                raise ActionError("前一段还在准备，请稍等。", 409)

            async def synthesize():
                try:
                    return await self.service.voice.synthesize(access.origin, chapter.sections[index])
                except ActionError:
                    raise
                except Exception as error:
                    logger.info("Play Together novel narration failed (%s)", type(error).__name__)
                    raise ActionError("这一段语音暂时没接上，可以重新播放。", 503) from None

            task = asyncio.create_task(synthesize(), name="play-together-novel-audio")
            self.audio[audio_key] = task
            task.add_done_callback(lambda done: self.audio_done(audio_key, done))
        data, content_type = await asyncio.shield(task)
        current = self.book(*key)
        if (self.plugin.state.accesses.get(digest) is not access or not current
                or not current.find_chapter(chapter.chapter_id) or not self.enabled):
            raise ActionError("小说朗读已切换，请从当前进度继续。", 409)
        return self.service.http.Response(body=data, content_type=content_type)

    def audio_done(self, key, task):
        self.audio.pop(key, None)
        if not task.cancelled():
            task.exception()

    async def write(self, identifier, premise, previous):
        payload = {"premise": previous.premise if previous else premise, "chapter": previous.chapter + 1 if previous else 1}
        if previous:
            payload.update(title=previous.title, continuity=previous.continuity, previous_ending="\n".join(previous.sections[-4:]))
        prompt = json.dumps(payload, ensure_ascii=False)
        try:
            async with asyncio.timeout(75):
                raw = await self.generate(prompt)
            raw = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw.strip())
            result = json.loads(raw)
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
