"""Private work selection and story archiving through the optional companion."""

import re

from astrbot.api import logger

from .framework import ActionError
from .interactive_story import INTERACTIVE_STORIES
from .interop import conversation_key
from .novel import MAX_TEXT, split_for_reading
from .state import Novel

LITERARY_PATH = "/api/games/literary/workshop"
REFERENCE = re.compile(r"[a-zA-Z0-9_-]{1,100}")


def story_for_player(plugin, origin, player, room_id=""):
    scope = conversation_key(origin)
    room = plugin.state.rooms.get(scope)
    if room and room.player_id == player:
        if ((not room_id or room.uid == room_id) and room.game in INTERACTIVE_STORIES
                and "workshop_web" not in room.data):
            return {"id": room.uid, **room.data}
        if not room_id and room.game == "story" and "workshop_web" not in room.data:
            return {}
    result = plugin.result_for(origin, player)
    previous = result.last_room if result else {}
    if (previous.get("game") in INTERACTIVE_STORIES and (not room_id or previous.get("id") == room_id)
            and "chapters" in previous.get("view", {})):
        return {"id": previous["id"], **previous.get("view", {})}
    return {}


def prepare_reading(book, works):
    if not isinstance(works, list) or not 1 <= len(works) <= 100:
        raise ActionError("作品簿里没有找到可朗读的正文。", 404)
    entries = []
    for work in works:
        if not isinstance(work, dict):
            raise ActionError("作品格式不适合小屋朗读。", 409)
        reference, title, body = work.get("id"), work.get("title"), work.get("body")
        if (not isinstance(reference, str) or not REFERENCE.fullmatch(reference)
                or not isinstance(title, str) or not isinstance(body, str) or not 1 <= len(body.strip()) <= MAX_TEXT):
            raise ActionError("作品格式不适合小屋朗读。", 409)
        chapter = work.get("chapter")
        number = chapter if type(chapter) is int and chapter > 0 else None
        name = work.get("chapter_title")
        name = name.strip()[:80] if isinstance(name, str) else ""
        entries.append(("literary-arts-" + reference, title[:80] or "作品朗读", split_for_reading(body), number, name))
    if not book:
        return entries, False

    def matches(actual, expected):
        return actual == expected or actual.startswith(expected + "-")

    if any(matches(chapter.chapter_id, entries[-1][0]) for chapter in [book, *book.chapters.values()]):
        return [], False
    if not book.premise:
        existing = sorted([book, *book.chapters.values()], key=lambda item: item.chapter)
        for index, entry in enumerate(entries[:-1]):
            if matches(book.chapter_id, entry[0]) and all(
                    matches(chapter.chapter_id, entry[0]) for chapter, entry in zip(reversed(existing), reversed(entries[:index + 1]))):
                return entries[index + 1:], False
    return entries, True


class WebLiteraryRoom:
    def __init__(self, service):
        self.service = service
        self.plugin = service.plugin

    def peer(self, access, capability):
        if access.player_id:
            return getattr(self.plugin.literary_peer(access.origin, capability), "companion_room_exchange", None)
        return None

    async def exchange(self, access, action, **payload):
        capability = "room_archive" if action == "archive" else "room_transfer"
        channel = self.peer(access, capability)
        if not channel or self.plugin.closing:
            raise ActionError("作品簿联动暂未开放，请在原私聊检查两个插件的设置。", 403)
        try:
            view = await self.plugin.runtime.view(access.origin, access.player_id, access.player_name)
            return await channel(access.origin, sender=access.player_id, persona=getattr(view, "persona_id", "default"),
                                 action=action, **payload)
        except Exception as error:
            logger.info("Play Together work exchange unavailable (%s)", type(error).__name__)
            raise ActionError("这次没有接通作品簿，请检查联动设置后重试。", 503) from None

    async def state(self, request):
        access = request[self.service.game_access_key]
        if not self.service.novel.enabled:
            raise ActionError("小说朗读暂未开放。", 403)
        return self.service.http.json_response({"works": await self.exchange(access, "list")})

    async def action(self, request):
        access = request[self.service.game_access_key]
        if request.content_type != "application/json":
            raise ActionError("请在小屋页面操作。", 415)
        body = await request.json()
        if not isinstance(body, dict):
            raise ActionError("请从当前页面重新操作。", 400)
        if body.get("action") == "archive":
            identifier = body.get("room")
            if not isinstance(identifier, str) or not REFERENCE.fullmatch(identifier):
                raise ActionError("请从当前故事存入作品簿。", 400)
            story = story_for_player(self.plugin, access.origin, access.player_id, identifier)
            if not story.get("chapters"):
                raise ActionError("没有找到可存入的已完成章节。", 404)
            result = await self.exchange(access, "archive", story=story)
        elif body.get("action") == "read":
            result = await self.open_work(request, access, body)
        else:
            raise ActionError("没有找到这项作品簿操作。", 400)
        return self.service.http.json_response(result)

    async def open_work(self, request, access, body):
        if not self.service.novel.enabled:
            raise ActionError("小说朗读暂未开放。", 403)
        reference = body.get("work")
        if not isinstance(reference, str) or not REFERENCE.fullmatch(reference):
            raise ActionError("请选择作品。", 400)
        novel = self.service.novel
        key = (conversation_key(access.origin), access.player_id)
        book = novel.book(*key)
        if body.get("book") != (book.chapter_id if book else None) or key in novel.writers:
            raise ActionError("朗读进度刚有变化，请关闭后重新打开。", 409)
        digest, _ = self.service.authenticate(request)
        works = await self.exchange(access, "read", reference=reference)
        if (self.plugin.state.accesses.get(digest) is not access or self.plugin.closing
                or novel.book(*key) is not book or key in novel.writers or not novel.enabled):
            raise ActionError("朗读进度刚有变化，请关闭后重新打开。", 409)
        entries, replacing = prepare_reading(book, works)
        if replacing and body.get("replace") is not True:
            return {"confirm_replace": True}
        updated = None if replacing else book
        last_played = updated.last_played if updated else ""
        for identifier, title, sections, number, name in entries:
            label = name or (f"第 {number} 章" if number else "正文")
            if updated:
                updated = updated.next_chapter(identifier, label, sections)
                if number is not None:
                    updated.chapter = number
            else:
                updated = Novel(identifier, label, sections, chapter=number or 1, title=title)
        if entries:
            updated.last_played = last_played
            self.plugin.state.novels.setdefault(key[0], {})[key[1]] = updated
            await self.plugin.persist()
        return novel.snapshot(updated)
