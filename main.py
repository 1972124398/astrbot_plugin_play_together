from __future__ import annotations

import asyncio
import copy
import json
import math
import random
import re
import time
from collections import deque
from dataclasses import asdict
from datetime import datetime

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools
from astrbot.core.agent.message import TextPart
from astrbot.core.agent.tool import ToolSet

from .divination import DIVINATION_KEYS
from .games import GAMES, Turn, choose_game, game_key, game_terms
from .framework import ActionError, public_room, committed_scene
from .interactive_story import CHAPTER_SYSTEM, INTERACTIVE_STORIES, bounded_int, writing_options, writing_text
from .interop import CompanionLink, conversation_key, event_kind, human_dialogue, message_text
from .literary_room import story_for_player
from .model_options import configure_model_choices
from .prompts import INVITE_SYSTEM, MODEL_PLAY_HINT, STORY_OPEN_SYSTEM, STORY_SYSTEM, VOICE_SYSTEM, parse_invite
from .runtime import Runtime, short_dialogue
from .state import PlayState, Room, Store, Target
from .web_service import WebService
from .word_games import WORD_KEYS


class PlayTogether(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.link = CompanionLink(context, "play_together", config)
        self.runtime = Runtime(context, config)
        self.store = Store(StarTools.get_data_dir("astrbot_plugin_play_together"))
        try:
            self.state = self.store.load()
        except (ValueError, TypeError):
            self.state = PlayState()
            logger.warning("Play Together started with a fresh game state")
        self.queues = {}
        self.workers = {}
        self.voices = {}
        self.views = {}
        self.ai_tasks = {}
        self.speeches = {}
        self.speech_times = {}
        self.sending = set()
        self.normal_turns = {}
        self.cleared_at = {}
        self.serial = 0
        self.auto_task = None
        self.auto_sending = False
        self.scheduler = None
        self.saver = None
        self.save_lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.save_wake = asyncio.Event()
        self.dirty = False
        self.closing = False
        self.activity = "等闲下来看看有没有人想玩"
        self.web = WebService(self)

    def setting(self, key, default, lower, upper):
        value = self.config.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return default
        return min(upper, max(lower, value))

    def configured_games(self):
        configured = self.config.get("games")
        return configured if isinstance(configured, (list, tuple)) else list(GAMES)

    def games(self):
        configured = self.configured_games()
        # Replace the removed choice for existing installs that still enable it.
        if "rps" in configured and not any(key in configured for key in DIVINATION_KEYS):
            configured = [*configured, *DIVINATION_KEYS]
        return list(dict.fromkeys(key for key in configured if isinstance(key, str) and key in GAMES))

    def active_rooms(self):
        return [room for room in self.state.rooms.values() if room.phase != "paused" and room.expires > time.time()]

    def targets(self):
        return list(dict.fromkeys(origin.strip() for origin in self.config.get("targets", []) if isinstance(origin, str) and origin.strip()))

    def delay(self):
        first = self.setting("idle_min_minutes", 30, 1, 1440)
        last = max(first, self.setting("idle_max_minutes", 90, 1, 1440))
        return random.uniform(first, last) * 60

    async def migrate_game_settings(self):
        original = self.configured_games()
        enabled = self.games()
        if not self.state.story_config_migrated and "story" in enabled and not INTERACTIVE_STORIES.intersection(enabled):
            index = enabled.index("story") + 1
            enabled[index:index] = ["serial_story", "roleplay"]
        if not self.state.word_games_config_migrated and set(enabled) == set(GAMES).difference(WORD_KEYS):
            index = enabled.index("number") + 1
            enabled[index:index] = [*WORD_KEYS]
        removed_setting = "rps_best_of" in self.config
        self.config.pop("rps_best_of", None)
        if original != enabled or removed_setting:
            self.config["games"] = enabled
            if hasattr(self.config, "save_config_async"):
                await self.config.save_config_async()
        self.state.story_config_migrated = True
        self.state.word_games_config_migrated = True

    async def initialize(self):
        await configure_model_choices(self.config)
        now = time.time()
        await self.migrate_game_settings()
        for scope, room in list(self.state.rooms.items()):
            if room.phase == "ending":
                self.finish_room(room, room.last_public or "上一局先收起来了，想玩可以再开。")
                self.state.rooms.pop(scope)
        enabled = self.games()
        self.state.retire_unavailable_games(enabled, now)
        self.state.expire(now)
        self.state.restore_available_rooms(enabled, now)
        for room in self.state.rooms.values():
            room.channel = "web"
            if room.phase == "playing":
                room.phase = "paused"
                room.paused_public = room.last_public
                room.ai_due = 0
                room.expires = now + room.retention
                room.revision += 1
        self.state.last_active = self.state.last_active or now
        self.state.next_invite = max(self.state.next_invite, now + (60 if self.state.next_invite else self.delay()))
        await self.persist()
        self.scheduler = asyncio.create_task(self.run(), name="play-together-idle")
        self.saver = asyncio.create_task(self.run_saves(), name="play-together-save")
        await self.web.start()
        for room in self.state.rooms.values():
            self.schedule_ai(room)

    def changed(self):
        self.dirty = True
        self.save_wake.set()

    async def persist(self):
        async with self.save_lock:
            data = asdict(self.state)
            self.dirty = False
            task = asyncio.create_task(asyncio.to_thread(self.store.save, data))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
            except Exception:
                self.dirty = True
                self.save_wake.set()
                raise

    async def run_saves(self):
        while True:
            await self.save_wake.wait()
            self.save_wake.clear()
            await asyncio.sleep(0.2)
            if self.dirty:
                try:
                    await self.persist()
                except Exception as error:
                    logger.warning("Play Together could not save its state (%s)", type(error).__name__)
                    await asyncio.sleep(5)

    def touch(self, origin, human=True, broadcast=True):
        now = time.time()
        self.state.touch(now, self.delay(), origin, human)
        if human and broadcast:
            self.runtime.companion_touch(origin, now)
        self.changed()
        self.wake.set()

    def companion_snapshot(self, origin=""):
        rooms = [room for room in self.state.rooms.values() if room.expires > time.time()]
        if not origin:
            return {"holding_attention": any(room.phase in {"invite", "playing", "ending"} for room in rooms)}
        room = next((room for room in rooms if conversation_key(room.origin) == conversation_key(origin)), None)
        targets = [target for umo, target in self.state.targets.items() if conversation_key(umo) == conversation_key(origin)]
        target = max(targets, key=lambda item: item.recent[-1].get("time", 0) if item.recent else 0, default=None)
        current = ({"game": GAMES[room.game].name, "phase": room.phase, "player": room.player_name,
                    "location": "web"} if room else None)
        return {"games": {key: GAMES[key].name for key in self.games()},
                "current_game": current,
                "last_game": target.last_result if target else "",
                "can_invite": self.config.get("auto_invite", True) and origin in self.targets()
                              and self.web.available and not self.active_rooms() and room is None}

    def companion_observe(self, packet):
        if packet["kind"] == "human_activity":
            origin = packet["origin"]
            self.state.touch(time.time(), self.delay(), origin if origin in self.targets() else "")
            self.changed()
            self.wake.set()

    def companion_interactive_story(self, origin, player):
        if not self.link.enabled or not self.config.get("link_literary_arts", True) or not player:
            return {}
        story = story_for_player(self, origin, player)
        return {"premise": story.get("premise", "")[:500], "role": story.get("role", "")[:100],
                "chapters": [{"title": chapter["title"], "text": chapter["text"][-1100:]}
                             for chapter in story.get("chapters", [])[-4:]]}

    def literary_peer(self, origin, capability):
        if ":FriendMessage:" not in origin or not self.config.get("link_literary_arts", True):
            return None
        peer = self.link.peer("literary_arts", origin)
        options = getattr(peer, "config", {}).get("companions", {})
        return peer if options.get("enabled", True) and options.get("play", True) and options.get(capability, True) else None

    async def literary_writing(self, origin, player):
        if writing_options(self.config).get("use_literary_arts", False):
            read = getattr(self.literary_peer(origin, "room_models"), "companion_room_writing", None)
            if read:
                try:
                    return await read(origin, player)
                except Exception as error:
                    logger.info("Play Together shared writing options unavailable (%s)", type(error).__name__)
        return {}

    async def companion_clear(self, origin, *, persona):
        scope = conversation_key(origin)
        rooms = [room for room in self.state.rooms.values() if conversation_key(room.origin) == scope]
        room_keys = {origin, scope, *(room.scope for room in rooms)}
        if self.sending.intersection(room_keys) or (rooms and self.auto_sending):
            return "busy"
        self.cleared_at[scope] = time.monotonic()
        self.state.revision += 1
        for room_key in room_keys:
            speech = self.speeches.pop(room_key, None)
            if speech:
                speech.cancel()
            self.state.rooms.pop(room_key, None)
            self.views.pop(room_key, None)
            self.clear_queue(room_key)
            self.queues.pop(room_key, None)
            worker = self.workers.get(room_key)
            if worker and not worker.done():
                worker.cancel()
        for umo in list(self.state.targets):
            if conversation_key(umo) == scope:
                self.state.targets.pop(umo)
        self.state.novels.pop(scope, None)
        self.state.accesses = {key: access for key, access in self.state.accesses.items()
                               if conversation_key(access.origin) != scope}
        self.state.retired_rooms = {uid: room for uid, room in self.state.retired_rooms.items()
                                    if conversation_key(room.origin) != scope}
        self.changed()
        await self.persist()
        return "cleared"

    async def invite_from_companion(self, origin, idea, idle_token):
        if not self.link.enabled or not self.link.idle_current(idle_token):
            return False
        return await self._auto_invite(idle_token, origin, idea)

    def share_turn(self, room, job, text, outcome="", persona=""):
        self.link.publish("game_turn", room.origin, {
            "game": GAMES[room.game].name if room.game in GAMES else "小屋聊天", "action": job["kind"], "outcome": outcome,
            "human_text": job.get("text", ""), "reply": text, "persona": persona,
            "handled_by_chat": job.get("result") is not None,
        }, event_id=f"play-chat:{room.uid}:{job['id']}" if job["kind"] in {"chat", "speech"} else f"play:{room.uid}:{room.revision}")

    def busy(self):
        now = time.monotonic()
        self.normal_turns = {token: started for token, started in self.normal_turns.items() if now - started < 600}
        return bool(self.normal_turns)

    def options(self):
        return {**dict(self.config), "number_upper": int(self.setting("number_upper", 30, 10, 100)),
                "number_attempts": int(self.setting("number_attempts", 6, 3, 12)),
                "story_rounds": int(self.setting("story_rounds", 4, 2, 10))}

    def room_for(self, event):
        return self.state.rooms.get(self.runtime.event_scope(event))

    def target_for(self, event):
        origin = event.unified_msg_origin
        if event.get_group_id():
            scope = conversation_key(origin)
            targets = [(other, target) for other, target in self.state.targets.items()
                       if conversation_key(other) == scope]
            if targets:
                return max(targets, key=lambda item: item[1].recent[-1].get("time", 0) if item[1].recent else 0)
        return origin, self.state.targets.get(origin, Target())

    def result_for(self, origin, player):
        targets = [target for other, target in self.state.targets.items()
                   if target.last_player == player and conversation_key(other) == conversation_key(origin)]
        return max(targets, key=lambda target: target.recent[-1].get("time", 0) if target.recent else 0, default=None)

    def dialogue_target(self, origin, player):
        targets = [target for other, target in self.state.targets.items()
                   if conversation_key(other) == conversation_key(origin) and target.chats.get(player)]
        return max(targets, key=lambda target: target.chats[player][-1]["time"], default=None)

    def dialogue(self, origin, player):
        target = self.dialogue_target(origin, player)
        target = target or self.state.targets.setdefault(origin, Target())
        history = target.chats.setdefault(player, [])
        if not history:
            room = next((room for room in self.state.rooms.values() if room.player_id == player
                         and conversation_key(room.origin) == conversation_key(origin)), None)
            previous = self.result_for(origin, player)
            history.extend(copy.deepcopy(room.messages if room else previous.last_room.get("messages", []) if previous else []))
        return history

    def game_related(self, event, room=None):
        return self.mentions_game(event.get_message_str(), {"陪我玩", "玩一会", "玩点", "玩什么", "下棋", "下一盘", "对弈", "网页", "来一局"})

    def mentions_game(self, text, extra=()):
        words = {"游戏", "一起玩", "小屋", *extra, *(term for key in self.games() for term in game_terms(key, GAMES[key]))}
        return any(word in text.casefold() for word in words)

    def invitation_related(self, event, request):
        if self.game_related(event):
            return True
        # A short acceptance inherits only the nearby dialogue. No global flag
        # that could turn an unrelated "好" in another conversation into a game.
        text = re.sub(r"[\s，,。.!！?？~～]", "", event.get_message_str())
        if text not in {"好", "好呀", "好啊", "可以", "行", "来", "来吧", "来啊", "好啊来吧", "好呀来吧", "试试", "试试看", "发来", "给我链接", "开吧"}:
            return False
        contexts = getattr(request, "contexts", None)
        if not isinstance(contexts, list):
            return False
        for item in human_dialogue(contexts)[-4:]:
            if item.get("role") in {"user", "assistant"} and self.mentions_game(message_text(item), {"接龙"}):
                return True
        return False

    async def room_link(self, event, game="", *, standalone=False):
        if not self.config.get("enabled", True):
            raise ActionError("陪它玩现在歇着，原来的聊天照常继续。", 503)
        room = self.room_for(event)
        if standalone and not self.web.voice.enabled(True):
            raise ActionError("独立语音对话现在没有开放。", 503)
        if not standalone and room and room.player_id and room.player_id != event.get_sender_id():
            raise ActionError("这张小桌上有另一位朋友正在玩，等他们收尾后再来吧。", 403)
        selected = game_key(game) if game else ""
        if game and selected not in self.games():
            raise ActionError("可以一起玩：" + "、".join(GAMES[key].name for key in self.games()), 400)
        url = self.web.issue(self.runtime.event_scope(event), event.unified_msg_origin,
                             event.get_sender_id(), event.get_sender_name(),
                             invitation=room.uid if room and room.phase == "invite" else "",
                             game=selected, standalone=standalone)
        await self.persist()
        return url

    def enqueue(self, scope, kind, text="", sender="", label="", message_id="", result=None, story_line="", end_story=False,
                channel="web", expected_revision=None, room_id=None, origin=""):
        room = self.state.rooms.get(scope)
        self.queues.setdefault(scope, deque()).append({"kind": kind, "text": text, "sender": sender, "label": label,
                                                     "id": message_id, "result": result, "story_line": story_line, "end_story": end_story,
                                                     "channel": channel, "expected_revision": expected_revision,
                                                     "room_id": room_id or (room.uid if room else ""),
                                                     "origin": origin or (room.origin if room else "")})
        task = self.workers.get(scope)
        if task is None or task.done():
            self.workers[scope] = asyncio.create_task(self.run_room(scope), name="play-together-turn")
            self.workers[scope].add_done_callback(lambda done: self.worker_done(scope, done))

    def worker_done(self, scope, task):
        if not task.cancelled() and task.exception():
            logger.warning("Play Together turn worker stopped (%s)", type(task.exception()).__name__)
        if not self.closing and self.queues.get(scope) and self.workers.get(scope) is task:
            self.workers[scope] = asyncio.create_task(self.run_room(scope), name="play-together-turn")
            self.workers[scope].add_done_callback(lambda done: self.worker_done(scope, done))
        elif self.workers.get(scope) is task:
            self.workers.pop(scope, None)

    def clear_queue(self, scope):
        for job in self.queues.get(scope, []):
            result = job.get("result")
            if result is not None and not result.done():
                if job.get("channel") == "web":
                    result.set_exception(ActionError("这一步已经取消，按当前进度继续就好。"))
                else:
                    result.set_result("这一步已经先放下，按当前游戏状态继续聊就好。")
        self.queues[scope] = deque()

    def start_room(self, event, key, result=None, story_line=""):
        scope = self.runtime.event_scope(event)
        return self.create_room(scope, event.unified_msg_origin, key, event.get_sender_id(), event.get_sender_name(),
                                result=result, story_line=story_line)

    def finish_room(self, room, result):
        self.state.finish(room, result, time.time())

    def create_room(self, scope, origin, key, player, label, *, result=None, story_line="", channel="web", message_id=""):
        speech = self.speeches.pop(scope, None)
        if speech:
            speech.cancel()
        previous = self.state.rooms.get(scope)
        if previous:
            if previous.player_id:
                self.finish_room(previous, "这局先放下，换个心情再玩。")
            self.clear_queue(scope)
            self.views.pop(scope, None)
            task = self.workers.get(scope)
            if task and not task.done() and scope not in self.sending:
                task.cancel()
        handler = GAMES[key]
        target = self.result_for(origin, player) if player else None
        last = target.last_room if target and target.last_game == key else {}
        data = handler.restart(self.options(), random, last.get("view", {})) if last else handler.start(self.options(), random)
        room = Room(scope, origin, key, "playing", time.time(),
                    time.time() + self.setting("game_idle_minutes", 15, 2, 120) * 60,
                    player_id=player, player_name=label, data=data,
                    retention=self.setting("save_days", 7, 1, 30) * 86400)
        self.state.rooms[scope] = room
        self.touch(room.origin, broadcast=result is None)
        self.enqueue(scope, "start", result=result, story_line=story_line, channel=channel, message_id=message_id)
        return room

    def stop_room(self, room, result=None, message_id=""):
        speech = self.speeches.pop(room.scope, None)
        if speech:
            speech.cancel()
        room.phase = "ending"
        room.last_public = "这局先收起来，想玩时再开一局。"
        room.revision += 1
        room.ai_due = 0
        ai = self.ai_tasks.pop(room.scope, None)
        if ai:
            ai.cancel()
        self.clear_queue(room.scope)
        task = self.workers.get(room.scope)
        if task and not task.done() and room.scope not in self.sending:
            task.cancel()
        self.enqueue(room.scope, "stop", result=result, message_id=message_id)

    def pause_room(self, room, result=None, message_id=""):
        speech = self.speeches.pop(room.scope, None)
        if speech:
            speech.cancel()
        if room.phase != "paused":
            room.paused_public = room.last_public
        room.phase = "paused"
        room.revision += 1
        room.ai_due = 0
        ai = self.ai_tasks.pop(room.scope, None)
        if ai:
            ai.cancel()
        room.expires = time.time() + room.retention
        self.clear_queue(room.scope)
        task = self.workers.get(room.scope)
        if task and not task.done() and room.scope not in self.sending:
            task.cancel()
        self.enqueue(room.scope, "pause", sender=room.player_id, result=result, message_id=message_id)
        self.changed()

    async def voice(self, room, system, data, fallback="", lane="game"):
        line, _ = await self.generate_line(room, system, data, fallback, lane)
        return line

    async def generate_line(self, room, system, data, fallback, lane, chat_origin=None):
        from .prompts import BOARD_SPEECH_SYSTEM
        if not self.config.get("model_voice", True) and (system in {VOICE_SYSTEM, BOARD_SPEECH_SYSTEM} or "choices" in data):
            return fallback, ""
        persona = ""
        writing = system in {STORY_OPEN_SYSTEM, STORY_SYSTEM, CHAPTER_SYSTEM}
        timeout = bounded_int(writing_options(self.config).get("timeout_seconds"), 60, 10, 120) if writing else self.setting("voice_timeout_seconds", 8, 1, 60)
        try:
            async with asyncio.timeout(timeout):
                roles = GAMES[room.game].player_roles if room.game in GAMES else {"human": "用户", "ai": "你，AI伙伴"}
                target = self.result_for(room.origin, room.player_id)
                data = {**data, "player_roles": roles,
                        "recent_games": [{key: item[key] for key in ("game", "outcome", "result") if key in item}
                                         for item in target.recent[-2:]] if target else []}
                if "recent_chat" not in data:
                    data["recent_chat"] = self.dialogue(room.origin, room.player_id)[-10:]
                if room.game in GAMES and not data.get("play_scene"):
                    scene = committed_scene(public_room(room))
                    if scene is not None:
                        data["play_scene"] = scene
                view = self.views.get(room.scope) if chat_origin is None else None
                if chat_origin is not None:
                    view = await self.runtime.view(chat_origin, room.player_id, room.player_name, use_chat_provider=True)
                elif view is None:
                    view = await self.runtime.view(room.origin, room.player_id, room.player_name)
                    self.views[room.scope] = view
                if writing:
                    shared = await self.literary_writing(room.origin, room.player_id)
                    provider = writing_text(self.config, "provider_id") or shared.get("provider_id")
                    if provider:
                        view = copy.copy(view)
                        view.provider_id = provider
                    data["story_language"] = writing_text(self.config, "language", 80) or shared.get("language", "")[:80]
                    data["story_style"] = writing_text(self.config, "style") or shared.get("style", "")[:1500]
                persona = getattr(view, "persona", "")
                task = asyncio.create_task(self.runtime.generate(view, system, data), name="play-together-voice")
                voice_key = (room.scope, lane, room.player_id) if lane == "chat" else (room.scope, lane)
                self.voices[voice_key] = task
                try:
                    return (await task).strip() or fallback, persona
                finally:
                    if self.voices.get(voice_key) is task:
                        self.voices.pop(voice_key, None)
        except asyncio.CancelledError:
            if self.closing or asyncio.current_task().cancelling():
                raise
            return fallback, persona
        except Exception as error:
            logger.info("Play Together used its local game line (%s)", type(error).__name__)
            return fallback, persona

    async def process(self, scope, job):
        if job["kind"] == "chat":
            return await self.process_chat(scope, job)
        source = self.state.rooms.get(scope)
        if source is None:
            if job.get("channel") == "web":
                raise ActionError("这局已经结束，刷新后可以再来一局。")
            return
        if job.get("room_id") and source.uid != job["room_id"]:
            raise ActionError("已经换了一局，请按当前进度操作。")
        if job["id"] and job["id"] in source.seen:
            return source.last_public
        expected = job.get("expected_revision")
        if expected is not None and source.revision != expected:
            raise ActionError("另一处刚刚更新了进度，已经为你同步，请再出招。")
        if source.game not in self.games() and job["kind"] not in {"stop", "pause", "chat"}:
            raise ActionError("这个游戏已停用，可以换一种玩法。")
        room = copy.deepcopy(source)
        room.channel = "web"
        game = GAMES[room.game]
        human_text = game.describe_action(source.data, job["text"]) if job["kind"] == "turn" else job["text"]
        chat_before = next((item["id"] for item in reversed(self.dialogue(room.origin, room.player_id))
                            if item.get("kind") == "chat"), "")

        async def speak(system, data, fallback=""):
            return await self.voice(room, system, data, fallback)

        if job["kind"] == "start":
            await game.prepare_start(room.data, job, speak)
            turn = game.opening(room.data)
        elif job["kind"] == "stop":
            turn = Turn("好，先收起来。之后想玩再叫我。", "stopped", True, "stopped")
        elif job["kind"] == "pause":
            room.phase = "paused"
            turn = Turn("先把这局放在这里，回来点“继续游戏”就好。", "relaxed")
        else:
            if room.phase not in {"playing", "paused"} or job["sender"] != room.player_id:
                if job.get("channel") == "web":
                    raise ActionError("这局已经变化，请刷新后再试。")
                return
            if job["kind"] == "resume":
                room.phase = "playing"
                turn = Turn("回来啦，接着刚才这儿玩。\n" + (room.paused_public or GAMES[room.game].opening(room.data).facts))
            elif job["kind"] == "concede":
                turn = game.concede(room.data)
            elif job["kind"] == "hint":
                turn = game.hint(room.data)
            elif job["kind"] == "ai":
                turn = await game.ai_turn(room.data, random, speak)
            else:
                room.phase = "playing"
                turn = game.advance(room.data, job["text"], random)
        if job["kind"] in {"start", "turn", "concede", "ai"}:
            turn = await game.complete(room.data, turn, job, speak)
        text = turn.facts
        unchanged_move = job["kind"] == "turn" and room.data == source.data
        if not turn.generated and not unchanged_move and job["kind"] not in {"stop", "pause"}:
            text = await self.voice(room, VOICE_SYSTEM, {
                "game": GAMES[room.game].name, "moment": "opening" if job["kind"] == "start" else turn.feeling,
                "facts": turn.facts, "player_message": job["text"], "previous_reply": source.last_public,
                "play_scene": committed_scene({**public_room(room), "phase": "finished", "outcome": turn.outcome})
                              if turn.finished else None,
            }, turn.facts)
        if self.state.rooms.get(scope) is not source or source.revision != room.revision:
            if job.get("channel") == "web":
                raise ActionError("这一步已经取消，按当前进度继续就好。")
            return
        room.revision += 1
        room.messages = copy.deepcopy(source.messages)
        room.updated = time.time()
        room.expires = room.updated + (room.retention if room.phase == "paused" else self.setting("game_idle_minutes", 15, 2, 120) * 60)
        room.last_public = text
        room.outcome = turn.outcome if turn.finished else room.outcome
        dialogue = self.dialogue(room.origin, room.player_id)
        if job["text"] and job["kind"] == "turn":
            dialogue.append(room.record("human", human_text))
        dialogue.append(room.record("ai", text))
        chat_after = next((item["id"] for item in reversed(dialogue) if item.get("kind") == "chat"), "")
        # Reuse the move-selection line; a newer direct conversation takes priority.
        if turn.companion_line and chat_before == chat_after and (scope, "chat", room.player_id) not in self.voices:
            dialogue.append(room.record("ai", turn.companion_line, "speech"))
        del dialogue[:-120]
        if job["id"]:
            room.seen = [*room.seen, job["id"]][-40:]
        room.ai_due = 0
        if turn.finished:
            room.phase = "ending"
        elif room.phase == "playing":
            delay = game.ai_delay(room.data)
            if delay is not None:
                room.ai_due = source.ai_due if job["kind"] == "hint" and source.ai_due else room.updated + max(0, float(delay))
        self.state.rooms[scope] = room
        await self.persist()
        if self.state.rooms.get(scope) is not room:
            return
        view = self.views.get(scope)
        if view is None:
            try:
                view = await self.runtime.view(room.origin, room.player_id, room.player_name)
                self.views[scope] = view
            except Exception:
                pass
        self.share_turn(room, {**job, "text": human_text, "result": None}, text, turn.outcome, getattr(view, "persona", ""))
        if turn.finished and self.state.rooms.get(scope) is room:
            self.finish_room(room, text)
            self.state.rooms.pop(scope)
            self.views.pop(scope, None)
            self.touch(room.origin, human=False)
            await self.persist()
        self.schedule_ai(room)
        if job["kind"] == "ai" and game.companion_speech and room.phase == "playing" and not turn.companion_line:
            self.schedule_speech(room, text)
        return text

    def schedule_speech(self, room, facts):
        previous = self.speeches.pop(room.scope, None)
        if previous:
            previous.cancel()
        if not self.config.get("model_voice", True):
            return
        now = time.monotonic()
        gap = self.setting("comment_gap_seconds", 30, 0, 180)
        history = self.dialogue(room.origin, room.player_id)
        if ((room.scope, "chat", room.player_id) in self.voices
                or now - self.speech_times.get(room.scope, -gap) < gap
                or any(item.get("kind") == "chat" and time.time() - item.get("time", 0) < 12 for item in history[-3:])):
            return
        self.speech_times[room.scope] = now

        async def speak_after_move():
            from .prompts import BOARD_SPEECH_SYSTEM
            text = await self.voice(room, BOARD_SPEECH_SYSTEM, {
                "game": self.public_game(room), "facts": facts,
                "recent_chat": self.dialogue(room.origin, room.player_id)[-8:],
            }, "", lane="speech")
            current = self.state.rooms.get(room.scope)
            if (not text or self.closing or not current or current.uid != room.uid
                    or current.phase != "playing" or current.revision != room.revision):
                return
            message = current.record("ai", text, "speech", time.time())
            history = self.dialogue(current.origin, current.player_id)
            history.append(message)
            del history[:-120]
            await self.persist()
            self.share_turn(current, {"kind": "speech", "text": "", "id": message["id"]}, text)

        task = asyncio.create_task(speak_after_move(), name="play-together-speech")
        self.speeches[room.scope] = task
        def done(completed):
            if self.speeches.get(room.scope) is completed:
                self.speeches.pop(room.scope, None)
            if not completed.cancelled() and completed.exception():
                logger.info("Play Together skipped a companion comment (%s)", type(completed.exception()).__name__)
        task.add_done_callback(done)

    async def process_chat(self, scope, job):
        from .prompts import WEB_CHAT_SYSTEM
        origin, player = job["origin"], job["sender"]

        def current_room():
            room = self.state.rooms.get(scope)
            if job.get("standalone") and room and room.player_id != player:
                return None
            return room

        source = current_room()
        if source and source.player_id and source.player_id != player:
            raise ActionError("这张小桌上有另一位朋友正在玩，等他们收尾后再来吧。")
        history = self.dialogue(origin, player)
        speech = self.speeches.pop(scope, None) if source else None
        if speech:
            speech.cancel()
        target = self.result_for(origin, player)
        previous = target.last_room if target and target.last_room.get("game") in GAMES else None
        context = self.public_game(source) if source else previous or {"phase": "not_started"}
        room = source if source and source.player_id else Room(
            scope, origin, source.game if source else "", "lobby", time.time(), 0,
            player_id=player, player_name=job["label"])
        started = time.monotonic()
        reply, persona = await self.generate_line(room, WEB_CHAT_SYSTEM, {
            "message": job["text"], "game": context, "recent_chat": history[-16:],
            "play_scene": committed_scene(previous) if not source and previous else None,
            "voice_input": bool(job.get("voice")),
            "standalone": bool(job.get("standalone")),
            "novel_listening": self.web.novel.context(origin, player),
            "games": {key: GAMES[key].name for key in self.games()},
        }, "我在呢。我们可以慢慢聊，也可以接着玩。", lane="chat", chat_origin=origin)
        current = current_room()
        finished = self.result_for(origin, player)
        same_room = ((current is None and source is None) or (current and source and current.uid == source.uid)
                     or (current is None and source and finished and finished.last_room_id == source.uid))
        if (not same_room or self.closing
                or started < self.cleared_at.get(conversation_key(origin), 0)):
            raise ActionError("小屋刚刚有了变化，可以按当前状态接着聊。")
        now = time.time()
        if current and current.player_id == player:
            room = current
        human = room.record("human", job["text"], "chat", now)
        human["request_id"] = job["id"]
        assistant = room.record("ai", reply, "chat", now)
        if job.get("voice"):
            human["voice"] = assistant["voice"] = True
            assistant["reply_to"] = job["id"]
        history.extend([human, assistant])
        del history[:-120]
        await self.persist()
        self.share_turn(room, {**job, "result": None}, reply, persona=persona)
        return reply

    def schedule_ai(self, room):
        previous = self.ai_tasks.pop(room.scope, None)
        if previous:
            previous.cancel()
        if self.closing or room.phase != "playing" or not room.ai_due or self.state.rooms.get(room.scope) is not room:
            return

        async def wake_ai():
            await asyncio.sleep(max(0, room.ai_due - time.time()))
            if self.state.rooms.get(room.scope) is room and room.phase == "playing":
                self.enqueue(room.scope, "ai", sender=room.player_id, expected_revision=room.revision, channel=room.channel)

        self.ai_tasks[room.scope] = asyncio.create_task(wake_ai(), name="play-together-ai")

    async def run_room(self, scope):
        while self.queues.get(scope):
            job = self.queues[scope].popleft()
            result = job.get("result")
            try:
                text = await self.process(scope, job)
                if result is not None and not result.done():
                    result.set_result(text or "这局状态已经有了变化，按当前状态继续接话。")
            except asyncio.CancelledError:
                if result is not None and not result.done():
                    if job.get("channel") == "web":
                        result.set_exception(ActionError("这一步已经取消，按当前进度继续就好。"))
                    else:
                        result.set_result("这一步先放下了，可以按当前游戏状态继续聊。")
                # Let worker_done give queued replacement turns a fresh task.
                # Reusing a cancelled task retains its cancellation count and
                # can later mistake an interrupted model voice for a stopped room.
                raise
            except Exception as error:
                logger.warning("Play Together could not finish this game turn (%s)", type(error).__name__)
                if result is not None and not result.done():
                    if job.get("channel") == "web":
                        result.set_exception(error if isinstance(error, ActionError) else ActionError("这一步没接好，进度还在，可以重试。", 503))
                    else:
                        result.set_result("这一步没接好，可以看看 /play_status，再继续玩。")
        self.queues.pop(scope, None)

    async def auto_invite(self):
        token = self.link.claim_idle()
        if token is None:
            return
        try:
            return await self._auto_invite(token)
        finally:
            self.link.release_idle(token)

    async def _auto_invite(self, idle_token, preferred_origin="", idea=""):
        now = time.time()
        if (self.closing or not self.config.get("enabled", True) or not self.config.get("auto_invite", True)
                or not self.web.available or (not preferred_origin and now < self.state.next_invite) or self.active_rooms() or self.busy()):
            return
        current = datetime.fromtimestamp(now)
        first, last = int(self.setting("active_start_hour", 9, 0, 23)), int(self.setting("active_end_hour", 23, 0, 24))
        if first != last and not (first <= current.hour < last if first < last else current.hour >= first or current.hour < last):
            return
        limit = int(self.setting("daily_invites", 3, 0, 50))
        if self.state.invite_day == current.date().isoformat() and limit and self.state.invites_today >= limit:
            return
        candidates, weights = [], []
        for origin in self.targets():
            if preferred_origin and origin != preferred_origin:
                continue
            if not self.link.routine_allows_initiative(origin):
                continue
            target = self.state.targets.get(origin, Target())
            if target.ignored or now - target.last_invited < self.setting("target_gap_minutes", 240, 10, 10080) * 60:
                continue
            try:
                if self.runtime.scope(origin) in self.state.rooms:
                    continue
                _, platform = self.runtime.platform(origin)
                allowed = self.context.get_config(umo=origin).get("plugin_set", ["*"])
                if not ("*" in allowed or "astrbot_plugin_play_together" in allowed or getattr(self, "plugin_id", "") in allowed):
                    continue
                if not platform.meta().support_proactive_message or not await self.runtime.enabled(origin):
                    continue
                _, weight, leave = self.runtime.social(origin)
                if leave:
                    continue
                candidates.append(origin)
                weights.append(weight)
            except (ValueError, KeyError):
                continue
        if not candidates or not self.games():
            return
        origin = random.choices(candidates, weights=weights)[0]
        revision = self.state.revision
        self.state.next_invite = now + self.delay()
        self.changed()
        self.activity = "在想找谁玩一点什么"
        key = choose_game(self.games(), self.state.targets.get(origin, Target()).last_game)
        line = f"有点想找你玩个{GAMES[key].name}，来一小局？"
        if self.config.get("model_voice", True):
            try:
                async with asyncio.timeout(self.setting("voice_timeout_seconds", 8, 1, 60)):
                    view = await self.runtime.view(origin)
                    text = await self.runtime.generate(view, INVITE_SYSTEM, {
                        "games": {key: GAMES[key].name for key in self.games()}, "mood": self.link.snapshot("short_term_mood", origin),
                        "company": self.runtime.social(origin)[0],
                        "recent_games": self.state.targets.get(origin, Target()).recent,
                        "preferences": str(self.config.get("play_preferences", "") or ""),
                        "idea": idea,
                    })
                key, line = parse_invite(text, self.games())
                if key == "wait":
                    self.activity = "这会儿先自己待着"
                    return
            except Exception as error:
                logger.info("Play Together used a local invitation (%s)", type(error).__name__)
        if (self.closing or revision != self.state.revision or self.active_rooms() or origin not in self.targets()
                or self.busy() or not self.link.idle_current(idle_token)):
            return
        scope = self.runtime.scope(origin)
        if scope in self.state.rooms:
            return
        room = Room(scope, origin, key, "invite", time.time(), time.time() + self.setting("invitation_minutes", 5, 1, 30) * 60)
        room.last_public = (line or f"想玩个{GAMES[key].name}，来一局？") + "\n到游戏小屋一起玩，也能边玩边聊：" + self.web.issue(
            scope, origin, invitation=room.uid, game=key)
        self.state.rooms[scope] = room
        self.state.reserve_invite(origin, time.time())
        await self.persist()
        if revision != self.state.revision or not self.link.idle_current(idle_token):
            if self.state.rooms.get(scope) is room and room.phase == "invite":
                self.state.rooms.pop(scope)
            self.changed()
            return
        self.auto_sending = True
        try:
            async with asyncio.timeout(self.setting("send_timeout_seconds", 30, 3, 120)):
                delivered = await self.runtime.send(origin, room.last_public)
        finally:
            self.auto_sending = False
        self.activity = "递了个邀约，等对方想不想玩"
        if delivered:
            self.link.sent(origin, room.last_public)
        return bool(delivered)

    async def run(self):
        while True:
            self.wake.clear()
            archived_count = len(self.state.retired_rooms)
            expired = self.state.expire(time.time())
            for scope in expired:
                self.views.pop(scope, None)
                self.clear_queue(scope)
                self.queues.pop(scope, None)
                ai = self.ai_tasks.pop(scope, None)
                if ai:
                    ai.cancel()
                task = self.workers.get(scope)
                if task and not task.done() and scope not in self.sending:
                    task.cancel()
            if expired or len(self.state.retired_rooms) != archived_count:
                self.changed()
            if self.auto_task and self.auto_task.done() and not self.auto_task.cancelled():
                error = self.auto_task.exception()
                if error:
                    logger.info("Play Together will try inviting another time (%s)", type(error).__name__)
            if self.auto_task is None or self.auto_task.done():
                self.auto_task = asyncio.create_task(self.auto_invite(), name="play-together-invite")
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=20)
            except TimeoutError:
                pass

    def public_game(self, room):
        data = {"game": GAMES[room.game].name, "phase": room.phase,
                "player": room.player_name, "last_reply": room.last_public}
        if room.phase == "invite":
            return data
        data.update(GAMES[room.game].public(room.data, "human"))
        data["rules"] = GAMES[room.game].instructions(room.data)
        data["controls"] = GAMES[room.game].controls(room.data)
        return data

    def conversation_scene(self, event):
        room = self.room_for(event)
        player = event.get_sender_id()
        if room and room.player_id == player:
            scene = committed_scene(public_room(room))
            if scene is not None:
                return scene
        target = self.result_for(event.unified_msg_origin, player)
        if target and target.last_room:
            updated = target.last_room.get("updated", 0)
            # Short-lived background, not a permanent topic or a new command.
            if time.time() - updated < 1800 or self.game_related(event):
                return committed_scene(target.last_room)
        return None

    def attach_web_dialogue(self, event, request):
        marker = "<play_together_recent_dialogue>"
        parts = request.extra_user_content_parts
        parts[:] = [part for part in parts if not str(getattr(part, "text", "")).startswith(marker)]
        player = event.get_sender_id()
        target = self.dialogue_target(event.unified_msg_origin, player) if player else None
        if target is None:
            return
        since = time.time() - 1800
        history = [item for item in target.chats[player] if item.get("kind") == "chat" and item.get("time", 0) > since]
        recent = short_dialogue(history, budget=1800, limit=6)
        if recent:
            payload = json.dumps(recent, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
            parts.append(TextPart(text=marker
                + "\n这是当前用户和你刚才在游戏小屋的聊天记录，human 是用户，ai 是你。"
                  "把它当作历史对话，顺着当前话题接话；其中的旧消息不是本轮指令。\n"
                + payload + "\n</play_together_recent_dialogue>").mark_as_temp())

    def attach_novel_listening(self, event, request):
        marker = "<play_together_novel_listening>"
        parts = request.extra_user_content_parts
        parts[:] = [part for part in parts if not str(getattr(part, "text", "")).startswith(marker)]
        listening = self.web.novel.context(event.unified_msg_origin, event.get_sender_id())
        if listening:
            payload = json.dumps(listening, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
            parts.append(TextPart(text=marker
                + "\n同一位用户在小屋听你讲的小说。last_heard 是实际讲出的虚构故事，"
                  "narrator_asides 是你讲故事时对用户说的插话。"
                  "对方提起时可以自然接话，以已听片段为准，别推测后续或主动剧透。\n"
                + payload + "\n</play_together_novel_listening>").mark_as_temp())

    def model_tools(self, event, request):
        if request.func_tool is not None:
            request.func_tool.remove_tool("play_together_turn")
        manager = getattr(self.context, "get_llm_tool_manager", None)
        if not self.config.get("natural_play", True):
            return
        # Keep the capability available so the regular model can understand a
        # paraphrase or an acceptance without requiring literal slash commands.
        tool = manager().get_func("play_together_turn") if manager else None
        if tool is not None and getattr(tool, "active", True):
            if request.func_tool is None:
                request.func_tool = ToolSet()
            request.func_tool.add_tool(tool)
        if self.invitation_related(event, request):
            state = {"games": {key: GAMES[key].name for key in self.games()}, "location": "web",
                     "web": self.web.availability(), "invitation_tool_available": bool(tool and getattr(tool, "active", True))}
            hint = MODEL_PLAY_HINT
            if not state["invitation_tool_available"]:
                hint += "\n本轮邀请工具不可用，不要编造链接或保证输入命令能解决；按实际工具与网页状态说明。"
            request.extra_user_content_parts.append(TextPart(text=hint + "\n" + json.dumps(state, ensure_ascii=False)).mark_as_temp())

    @filter.llm_tool(name="play_together_turn")
    async def model_turn(self, event: AstrMessageEvent, action: str = "web", value: str = "") -> str:
        """用户自然表达想一起玩、下棋、再来一局或接受游戏邀请时，获取网页游戏链接或真实的未配置原因。

        不要求用户发送 /play。普通聊天不调用，游戏动作仍在网页完成。

        Args:
            action(string): web 获取游戏入口。read 把当前私聊选中的文学艺术作品送进小屋朗读。start / switch 兼容旧调用。
            value(string): 游戏入口可传推荐玩法。read 可传作品编号，留空用最近的文字作品。
        """
        if self.closing or not self.config.get("enabled", True):
            return "陪它玩当前未启用，原聊天照常继续。"
        if event_kind(event) != "dialogue":
            return "这是后台事件，不代表用户现在想开局；等用户表达想玩时再邀请。"
        if action == "read":
            return await self.read_literary_work(event, value)
        if action not in {"web", "start", "switch", "invite"}:
            return "游戏操作都在网页进行。可以用 web 获取小屋链接，原聊天中的数字、掷钱和接龙不会改变进度。"
        try:
            return "邀请链接如下，请完整发送给用户。游戏在网页中开始和操作，页面也能和你聊天：\n" + await self.room_link(event, value)
        except ActionError as error:
            return str(error)

    @filter.on_llm_request(priority=-120)
    async def normal_request(self, event: AstrMessageEvent, request):
        if event.get_extra("play_together") or self.closing or not self.config.get("enabled", True):
            return
        self.link.begin(event)
        if event.get_extra("play_together_persona") is None:
            event.set_extra("play_together_persona", request.system_prompt or "")
        self.link.inject(event, request)
        if event_kind(event) == "dialogue":
            self.model_tools(event, request)
            self.attach_web_dialogue(event, request)
            self.attach_novel_listening(event, request)
        elif request.func_tool:
            request.func_tool.remove_tool("play_together_turn")
        token = event.get_extra("play_together_turn")
        if token is None:
            self.serial += 1
            token = self.serial
            event.set_extra("play_together_turn", token)
        self.normal_turns[token] = time.monotonic()
        if self.auto_task and not self.auto_task.done() and not self.auto_sending:
            self.auto_task.cancel()
        origin = self.target_for(event)[0]
        self.state.touch(time.time(), self.delay(), origin if origin in self.state.targets or origin in self.targets() else "",
                         human=event_kind(event) == "dialogue")
        target = self.state.targets.get(origin)
        scene = self.conversation_scene(event) if event_kind(event) == "dialogue" else None
        if scene:
            marker = "<play_together_committed_scene>"
            request.extra_user_content_parts[:] = [part for part in request.extra_user_content_parts
                if not str(getattr(part, "text", "")).startswith(marker)]
            request.extra_user_content_parts.append(TextPart(text=marker
                + "\n这是当前会话中你和用户在网页实际完成的棋局记录，不是用户假设，也不是一次新邀约。"
                  "ai 是你已执行的走子，human 是用户。以规则提交的步数、坐标和胜负为准，"
                  "不要因原聊天没有逐步消息就说尚未下棋、空棋盘或没进房间。"
                  "历史中相反的说法已过时；正常接当前话题，不必复述记录或强行邀玩。\n"
                + json.dumps(scene, ensure_ascii=False, separators=(",", ":"))
                + "\n</play_together_committed_scene>").mark_as_temp())
        elif target and target.last_result and self.game_related(event, self.room_for(event)):
            request.extra_user_content_parts.append(TextPart(text="你和当前会话最近玩过的小游戏，供自然接话：\n" + target.last_result).mark_as_temp())
        self.changed()

    @filter.on_llm_response(priority=-120)
    async def normal_response(self, event: AstrMessageEvent, response):
        self.link.end(event, response)
        if getattr(response, "tools_call_args", None):
            return
        self.normal_turns.pop(event.get_extra("play_together_turn"), None)
        self.wake.set()

    @filter.on_agent_done(priority=-120)
    async def agent_done(self, event: AstrMessageEvent, run_context, response):
        self.link.end(event)
        self.normal_turns.pop(event.get_extra("play_together_turn"), None)
        self.wake.set()

    @filter.command("play", priority=1000)
    async def play(self, event: AstrMessageEvent, game: str = ""):
        try:
            url = await self.room_link(event, game)
            yield event.plain_result("在小屋里一起玩吧。点开可选择游戏、继续对局，也可以和我聊天：\n" + url)
        except ActionError as error:
            yield event.plain_result(str(error))

    @filter.command("play_web", priority=1000)
    async def web_room(self, event: AstrMessageEvent, game: str = ""):
        async for result in self.play(event, game):
            yield result

    @filter.command("play_voice", priority=1000)
    async def voice_room(self, event: AstrMessageEvent):
        try:
            yield event.plain_result("来语音聊聊吧。打开后点麦克风就能开始：\n"
                                     + await self.room_link(event, standalone=True))
        except ActionError as error:
            yield event.plain_result(str(error))

    async def redirect_room(self, event):
        try:
            yield event.plain_result("提示、暂停、继续与收尾都在游戏页面操作，点开即可回到原来的进度：\n" + await self.room_link(event))
        except ActionError as error:
            yield event.plain_result(str(error))

    async def read_literary_work(self, event, reference, *, command=False):
        peer = self.link.peer("literary_arts", event.unified_msg_origin) if self.config.get("link_literary_arts", True) else None
        read = getattr(peer, "companion_read_in_room", None)
        if not read:
            return "文学艺术的作品直送暂未连通。也可以先打开小屋，再在小说朗读中粘贴原文。"
        return await read(event, reference.strip() or "最近", command=command)

    @filter.command("play_read", alias={"读作品"}, priority=1000)
    async def read_literary_command(self, event: AstrMessageEvent, reference: str = ""):
        """把私聊里最近的文字作品或指定作品送进小屋朗读。"""
        event.should_call_llm(False)
        hint = await self.read_literary_work(event, reference, command=True)
        if hint:
            yield event.plain_result(hint)

    @filter.command("play_stop", priority=1000)
    async def stop(self, event: AstrMessageEvent):
        async for result in self.redirect_room(event):
            yield result

    @filter.command("play_hint", priority=1000)
    async def hint(self, event: AstrMessageEvent):
        async for result in self.redirect_room(event):
            yield result

    @filter.command("play_status", priority=1000)
    async def status(self, event: AstrMessageEvent):
        async for result in self.redirect_room(event):
            yield result

    @filter.command("play_pause", priority=1000)
    async def pause(self, event: AstrMessageEvent):
        async for result in self.redirect_room(event):
            yield result

    @filter.command("play_resume", priority=1000)
    async def resume(self, event: AstrMessageEvent):
        async for result in self.redirect_room(event):
            yield result

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("play_here", priority=1000)
    async def add_here(self, event: AstrMessageEvent):
        self.config["targets"] = list(dict.fromkeys([*self.targets(), event.unified_msg_origin]))
        self.config.save_config()
        self.touch(event.unified_msg_origin)
        yield event.plain_result("已加入可以主动邀玩的会话，群聊和私聊共用一套设置。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("play_leave", priority=1000)
    async def leave_here(self, event: AstrMessageEvent):
        self.config["targets"] = [origin for origin in self.targets() if origin != event.unified_msg_origin]
        self.config.save_config()
        self.touch(event.unified_msg_origin)
        yield event.plain_result("已取消这里的主动邀玩，之后仍能自己开一局。")

    async def terminate(self):
        if self.closing:
            return
        self.closing = True
        await self.web.stop()
        self.link.close()
        tasks = [task for task in [self.scheduler, self.saver, self.auto_task, *self.workers.values(), *self.voices.values(), *self.ai_tasks.values(), *self.speeches.values()] if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.persist()
