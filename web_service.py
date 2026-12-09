"""Optional same-origin H5 service. All gameplay goes through the chat worker."""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from .framework import ActionError, catalog, public_room
from .games import game_key, choose_game
from .interactive_story import INTERACTIVE_STORIES
from .literary_room import LITERARY_PATH, WebLiteraryRoom
from .novel import NOVEL_PATH, WebNovel
from .state import WebAccess
from .story_media import IDIOM_PICTURE_PATH, ILLUSTRATION_PATH, WebStoryMedia
from .web_voice import VOICE_PATH, WebVoice, standalone_mode


PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
                               "base-uri 'self'; frame-ancestors 'none'; form-action 'self'",
}


class WebService:
    def __init__(self, plugin):
        self.plugin = plugin
        self.runner = None
        self.site = None
        self.error = ""
        self.base_url = ""
        self.pending = {}
        self.assets = Path(__file__).with_name("web")
        self.relay = None
        self.voice = WebVoice(self)
        self.novel = WebNovel(self)
        self.story_media = WebStoryMedia(self)
        self.literary = WebLiteraryRoom(self)

    @property
    def available(self):
        return self.runner is not None and bool(self.base_url) and (self.relay is None or self.relay.connected)

    def availability(self):
        """Describe the real prerequisite; unavailable is not command-only mode."""
        if not self.plugin.config.get("web_enabled", False):
            return {"ready": False, "reason": "网页游戏还没启用，需在陪它玩配置中开启 web_enabled，并填写手机可访问的 web_public_url 后重载插件。"}
        if self.error:
            return {"ready": False, "reason": f"网页游戏服务启动失败（{self.error}），需检查监听地址、端口与公开地址后重载插件。"}
        if not self.base_url:
            return {"ready": False, "reason": "网页游戏尚未设置访问地址，需填写手机可访问的 web_public_url 后重载插件。"}
        if self.runner is None:
            return {"ready": False, "reason": "网页游戏服务尚未启动，保存网页配置后请重载陪它玩插件。"}
        if self.relay is not None and not self.relay.connected:
            return {"ready": False, "reason": "云服务器中继还未连通，正在自动重连；请检查中继地址、连接密钥和云端服务。局面仍保存在本地。"}
        return {"ready": True}

    async def start(self):
        if self.runner is not None:
            return
        if not self.plugin.config.get("web_enabled", False) or not self.plugin.config.get("enabled", True):
            return
        from astrbot.api import logger
        try:
            from aiohttp import web
            from .relay_client import GAME_API_PREFIX, RelayClient
            self.http = web
            self.game_access_key = web.RequestKey("play_access", WebAccess) if hasattr(web, "RequestKey") else "play_access"
            relay_url = str(self.plugin.config.get("web_relay_url", "") or "").strip().rstrip("/")
            raw = relay_url or str(self.plugin.config.get("web_public_url", "") or "").strip().rstrip("/")
            parsed = urlsplit(raw)
            if raw and (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                        or parsed.password or parsed.query or parsed.fragment):
                raise ValueError("Web public URL must be an http(s) URL without credentials, query or fragment")
            self.base_url = raw
            self.path = (parsed.path.rstrip("/") if raw else "") + "/"

            @web.middleware
            async def boundary(request, handler):
                try:
                    if not self.plugin.config.get("enabled", True):
                        raise ActionError("陪它玩现在歇着，稍后再回来吧。", 503)
                    if request.path.startswith("/api/") and request.headers.get("Sec-Fetch-Site") == "cross-site":
                        raise ActionError("请从原来的游戏链接进入。", 403)
                    game_api = request.path.startswith(GAME_API_PREFIX)
                    if not game_api and request.method == "POST" and request.content_type != "application/json":
                        raise ActionError("请使用游戏页面提交操作。", 415)
                    if request.method == "POST" or (game_api and request.method not in {"GET", "HEAD", "OPTIONS"}):
                        origin = request.headers.get("Origin")
                        expected = urlsplit(self.base_url) if self.base_url else None
                        allowed = f"{expected.scheme}://{expected.netloc}" if expected else f"{request.scheme}://{request.host}"
                        if origin and origin != allowed:
                            raise ActionError("请从原来的游戏链接进入。", 403)
                    if game_api:
                        _, access = self.authenticate(request)
                        self.check_conversation(request, access)
                        request[self.game_access_key] = access
                    response = await handler(request)
                except ActionError as error:
                    response = web.json_response({"error": str(error)}, status=error.status)
                except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
                    response = web.json_response({"error": "这次输入没有读懂，请刷新后再试。"}, status=400)
                except web.HTTPException as error:
                    error.headers.update(PAGE_HEADERS)
                    raise
                response.headers.update(PAGE_HEADERS)
                return response

            app = web.Application(middlewares=[boundary], client_max_size=32 * 1024)
            self.register_routes(app.router)
            runner = web.AppRunner(app, access_log=None)
            self.runner = runner
            await runner.setup()
            self.site = web.TCPSite(runner, str(self.plugin.config.get("web_host", "127.0.0.1")),
                                    int(self.plugin.setting("web_port", 8765, 0, 65535)))
            await self.site.start()
            if relay_url:
                key = str(self.plugin.config.get("web_relay_key", "") or "").strip()
                if len(key) < 24:
                    raise ValueError("Relay key must match the cloud service and contain at least 24 characters")
                host = str(self.plugin.config.get("web_host", "127.0.0.1"))
                host = "127.0.0.1" if host == "0.0.0.0" else "::1" if host == "::" else host
                port = self.site._server.sockets[0].getsockname()[1]
                local = f"http://{'[' + host + ']' if ':' in host else host}:{port}"
                self.relay = RelayClient(self, relay_url, key, local)
                self.relay.start()
            logger.info("Play Together web room started%s", " (set web_public_url to send links)" if not raw else "")
        except Exception as error:
            self.error = type(error).__name__
            await self.stop()
            logger.warning("Play Together web unavailable (%s); platform conversations continue normally", self.error)

    def register_routes(self, router):
        router.add_get("/", self.index)
        router.add_get("/health", self.health)
        router.add_post("/api/session", self.session)
        router.add_get("/api/state", self.state)
        router.add_post("/api/action", self.action)
        router.add_get(VOICE_PATH, self.voice.capabilities, allow_head=False)
        router.add_put(VOICE_PATH, self.voice.upload)
        router.add_post(VOICE_PATH, self.voice.reply)
        router.add_get(NOVEL_PATH, self.novel.state, allow_head=False)
        router.add_post(NOVEL_PATH, self.novel.action)
        router.add_get(ILLUSTRATION_PATH, self.story_media.state, allow_head=False)
        router.add_post(ILLUSTRATION_PATH, self.story_media.action)
        router.add_get(IDIOM_PICTURE_PATH, self.story_media.picture_state, allow_head=False)
        router.add_post(IDIOM_PICTURE_PATH, self.story_media.picture_action)
        router.add_get(LITERARY_PATH, self.literary.state, allow_head=False)
        router.add_post(LITERARY_PATH, self.literary.action)
        router.add_get("/assets/{asset:.*}", self.asset)

    async def stop(self):
        if self.relay:
            await self.relay.stop()
            self.relay = None
        await self.novel.stop()
        await self.story_media.stop()
        tasks = list(self.pending.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.pending.clear()
        if self.runner:
            await self.runner.cleanup()
        self.voice.recordings.clear()
        self.runner = None
        self.site = None

    async def index(self, request):
        return self.http.FileResponse(self.assets / "index.html")

    async def health(self, request):
        data = {"ok": True}
        if self.relay:
            data["relay_connected"] = self.relay.connected
        return self.http.json_response(data)

    async def asset(self, request):
        relative = request.match_info["asset"]
        path = (self.assets / relative).resolve()
        if not path.is_relative_to(self.assets.resolve()) or not path.is_file():
            raise self.http.HTTPNotFound()
        return self.http.FileResponse(path)

    def issue(self, scope, origin, player_id="", player_name="", invitation="", game="", *, standalone=False):
        if not self.available:
            raise ActionError(self.availability()["reason"], 503)
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        self.plugin.state.accesses[digest] = WebAccess(scope, origin, player_id, player_name,
                                                      time.time() + self.plugin.setting("save_days", 7, 1, 30) * 86400,
                                                      invitation=invitation, game=game)
        self.plugin.changed()
        return self.base_url + ("/?mode=voice#" if standalone else "/#") + token

    async def invite(self, room):
        url = self.issue(room.scope, room.origin, room.player_id, room.player_name,
                         invitation=room.uid if not room.player_id else "")
        await self.plugin.persist()
        return url

    def access(self, token):
        if not isinstance(token, str) or not token or len(token) > 128:
            raise ActionError("用聊天里的游戏邀请链接，就能回到这里。", 401)
        digest = hashlib.sha256(token.encode()).hexdigest()
        access = self.plugin.state.accesses.get(digest)
        if not access or access.expires <= time.time():
            raise ActionError("这个邀请已到期，回聊天发 /play_web 就能拿到新链接。", 401)
        allowed = self.plugin.context.get_config(umo=access.origin).get("plugin_set", ["*"])
        if not any(name in allowed for name in ("*", "astrbot_plugin_play_together", getattr(self.plugin, "plugin_id", ""))):
            raise ActionError("这个聊天暂时没有开放陪它玩，联系管理员后再来吧。", 403)
        return digest, access

    def authenticate(self, request):
        return self.access(request.cookies.get("play_room", ""))

    @staticmethod
    def conversation_id(access):
        return hashlib.sha256(f"{access.scope}\0{access.player_id}".encode()).hexdigest()[:16]

    def check_conversation(self, request, access):
        expected = request.query.get("conversation")
        if expected is not None and expected != self.conversation_id(access):
            raise ActionError("这个窗口的会话已变更，请按当前页面重新操作。", 409)

    async def session(self, request):
        body = await request.json()
        if not isinstance(body, dict):
            raise ActionError("邀请格式不正确。", 400)
        _, access = self.access(body.get("token"))
        if not access.player_id:
            room = self.plugin.state.rooms.get(access.scope)
            if (not room or room.phase != "invite" or room.expires <= time.time() or access.invitation != room.uid):
                raise ActionError("这次邀约已结束，请在原聊天发 /play 获取个人入口。", 401)
            access.player_id = "web:" + secrets.token_hex(12)
            access.player_name = "你"
            await self.plugin.persist()
        response = self.http.json_response(self.snapshot(access, standalone_mode(request)))
        response.set_cookie("play_room", body["token"], httponly=True,
                            secure=urlsplit(self.base_url).scheme == "https", samesite="Strict",
                            path=self.path, max_age=max(1, int(access.expires - time.time())))
        return response

    def snapshot(self, access, standalone=False):
        plugin = self.plugin
        room = plugin.state.rooms.get(access.scope)
        owns = bool(room and access.player_id and room.player_id == access.player_id)
        invited = bool(room and not room.player_id and room.phase == "invite"
                       and (access.player_id or access.invitation == room.uid))
        target = self.last_target(access)
        games = plugin.games()
        previous = target.last_room if target and target.last_room.get("game") in games and access.player_id and target.last_player == access.player_id else None
        busy = bool(plugin.queues.get(access.scope) or (access.scope in plugin.workers and not plugin.workers[access.scope].done()))
        can_dialogue = bool(access.player_id) and self.voice.enabled(True)
        can_chat = can_dialogue if standalone else bool(access.player_id) and (not room or owns or invited)
        can_archive = bool(not standalone and self.literary.peer(access, "room_archive"))
        def with_media(snapshot):
            if snapshot:
                if snapshot["game"] in INTERACTIVE_STORIES:
                    return {**snapshot, "view": {**snapshot["view"], "can_illustrate": self.story_media.available(access),
                                                  "can_archive": can_archive}}
                if snapshot["game"] == "idiom_picture":
                    problem = self.story_media.picture_problem(access)
                    return {**snapshot, "view": {**snapshot.get("view", {}), "can_illustrate": not problem,
                                                  "picture_problem": problem, "picture_ready": self.story_media.picture_ready(snapshot["id"])}}
            return snapshot

        return {"stamp": time.time(), "games": catalog(games), "player": access.player_name or "你",
                "conversation_id": self.conversation_id(access),
                "suggested_game": access.game if access.game in games else "",
                "room": with_media(public_room(room)) if owns or invited else None,
                "previous": with_media(previous), "occupied": bool(room and not owns and not invited),
                "busy": busy if not room or owns or invited else False,
                "speaking": bool(plugin.speeches.get(access.scope) and not plugin.speeches[access.scope].done()) if owns else False,
                "can_start": bool(access.player_id or invited) and not (room and not owns and not invited),
                "can_chat": can_chat, "can_voice": can_chat and self.voice.enabled(standalone),
                "can_dialogue": can_dialogue,
                "can_novel": bool(access.player_id) and self.novel.enabled,
                "can_browse_works": bool(self.novel.enabled and self.literary.peer(access, "room_transfer")),
                "messages": plugin.dialogue(access.origin, access.player_id) if can_chat else [],
                "expires": access.expires}

    def last_target(self, access):
        return self.plugin.result_for(access.origin, access.player_id)

    async def state(self, request):
        _, access = self.authenticate(request)
        state = self.snapshot(access, standalone_mode(request))
        since = request.query.get("since")
        if since is None:
            return self.http.json_response(state)
        stamp = state.pop("stamp")
        serialized = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
        state_id = hashlib.sha256(serialized.encode()).hexdigest()
        if since == state_id:
            return self.http.json_response({"unchanged": True, "state_id": state_id, "stamp": stamp})
        return self.http.json_response({**state, "state_id": state_id, "stamp": stamp})

    async def action(self, request):
        digest, access = self.authenticate(request)
        self.check_conversation(request, access)
        body = await request.json()
        if not isinstance(body, dict):
            raise ActionError("操作格式不正确。", 400)
        identifier = body.get("id")
        if not isinstance(identifier, str) or not identifier or len(identifier) > 128:
            raise ActionError("请刷新页面后再试。", 400)
        standalone = standalone_mode(request)
        if any(item["id"] == identifier for item in access.receipts):
            return self.http.json_response(self.snapshot(access, standalone))
        lane = "chat" if body.get("action") == "chat" else "game"
        key = (digest, lane, identifier)
        task = self.pending.get(key)
        if task is None:
            # Multiple invitation links for one player share the same work lane.
            # Keep idempotent retries above; only different concurrent work is refused.
            def same_player(item_key):
                other = self.plugin.state.accesses.get(item_key[0])
                return other and (other.scope, other.player_id, item_key[1]) == (access.scope, access.player_id, lane)

            if any(not item.done() and same_player(item_key) for item_key, item in self.pending.items()):
                raise ActionError("我还在接上一步，稍等一下就好。")

            async def execute():
                if lane == "chat" and body.get("voice") is True:
                    text = await self.voice.transcribe(digest, access, identifier, standalone)
                    if self.plugin.state.accesses.get(digest) is not access:
                        raise ActionError("邀请已失效，请从原聊天重新进入。", 401)
                    self.voice.check_player(access, standalone)
                    body["value"] = text
                await self.perform(access, body, standalone)
                # Access may have been revoked by companion cleanup while an
                # AI was thinking. Never recreate it or write a stale receipt.
                if self.plugin.state.accesses.get(digest) is access:
                    access.receipts = [*access.receipts, {"id": identifier}][-40:]
                    await self.plugin.persist()

            task = asyncio.create_task(execute(), name="play-together-web-action")
            self.pending[key] = task
            task.add_done_callback(lambda done: self._done(key, done))
        await asyncio.shield(task)
        return self.http.json_response(self.snapshot(access, standalone))

    def _done(self, key, task):
        self.pending.pop(key, None)
        if not task.cancelled():
            task.exception()  # retrieve even when the HTTP client disconnected

    async def perform(self, access, body, standalone=False):
        plugin = self.plugin
        if plugin.closing:
            raise ActionError("游戏正在重新整理，稍后刷新就好。", 503)
        room = plugin.state.rooms.get(access.scope)
        action = body.get("action")
        value = body.get("value", "")
        if not isinstance(value, str) or len(value) > 4000:
            raise ActionError("这次输入没有读懂，请再试一次。", 400)
        if action not in {"start", "switch", "again", "move", "hint", "pause", "resume", "concede", "stop", "chat"}:
            raise ActionError("没有找到这一步操作。", 400)
        if standalone and (action != "chat" or not self.voice.enabled(True)):
            raise ActionError("当前入口用于语音对话。", 403)
        if not standalone and room and room.player_id and room.player_id != access.player_id:
            raise ActionError("这里有另一位朋友正在玩，等他们收尾后再来。", 403)
        if action == "chat":
            if not access.player_id or not value.strip():
                raise ActionError("写点想说的话，我们就能接着聊。", 400)
            plugin.touch(access.origin)
            await plugin.process_chat(access.scope, {"kind": "chat", "text": value, "sender": access.player_id,
                "label": access.player_name, "origin": access.origin, "id": body["id"], "result": None, "channel": "web",
                "voice": body.get("voice") is True, "standalone": standalone})
            return
        if room:
            if body.get("room_id") != room.uid:
                raise ActionError("进度刚刚变了，已为你同步，请按当前状态继续。")
            if action in {"pause", "stop"} and room.player_id and room.phase in {"playing", "paused"}:
                future = asyncio.get_running_loop().create_future()
                plugin.touch(room.origin)
                handler = plugin.pause_room if action == "pause" else plugin.stop_room
                handler(room, result=future, message_id=body["id"])
                await asyncio.shield(future)
                return
            if body.get("revision") != room.revision:
                raise ActionError("进度刚刚变了，已为你同步，请按当前状态继续。")
            if plugin.queues.get(room.scope) or (room.scope in plugin.workers and not plugin.workers[room.scope].done()):
                raise ActionError("我还在接上一步，稍等一下就好。")
            if body["id"] in room.seen:
                return
        elif body.get("room_id") is not None:
            target = self.last_target(access)
            if not target or target.last_player != access.player_id or target.last_room_id != body.get("room_id"):
                raise ActionError("这局已经换过了，请刷新后再来。")
            if body["id"] in target.last_room.get("requests", []):
                return
            if action not in {"again", "start"}:
                raise ActionError("这局已经结束，可以再来一局。")
        future = asyncio.get_running_loop().create_future()
        if action in {"start", "switch", "again"}:
            if room and room.phase not in {"invite"} and action == "start":
                raise ActionError("这局还在，可以继续玩，或选“换个游戏”。")
            key = game_key(value) if value else (room.game if room else None)
            if value and not key:
                raise ActionError("没有找到这个游戏，选一种已开放的玩法吧。", 400)
            target = self.last_target(access)
            if not key and action == "again" and target and target.last_player == access.player_id:
                key = target.last_game if target.last_game in plugin.games() else None
            key = key or choose_game(plugin.games())
            if key not in plugin.games():
                raise ActionError("这个游戏还没开放，可以选一种别的。", 400)
            if not access.player_id:
                if not room or room.phase != "invite" or room.uid != access.invitation:
                    raise ActionError("邀请已被接住，请回聊天获取你自己的链接。", 403)
                access.player_id = "web:" + secrets.token_hex(12)
                access.player_name = "网页里的朋友"
                access.invitation = ""
            plugin.create_room(access.scope, access.origin, key, access.player_id, access.player_name,
                               result=future, channel="web", message_id=body["id"])
            access.game = ""
        else:
            if not room or room.phase not in {"playing", "paused"} or not access.player_id:
                raise ActionError("先开始一局，我们再接着玩。")
            if action == "move" and not value.strip():
                raise ActionError("先写一点内容吧。", 400)
            if action == "move" and room.phase == "paused":
                raise ActionError("这局先放着呢，点“继续游戏”再出招。")
            if action in {"move", "hint", "concede"} and room.game == "idiom_picture" and not self.story_media.picture_ready(room.uid):
                raise ActionError("请先生成这道题的图片。")
            kind = {"move": "turn"}.get(action, action)
            if kind == "pause":
                room.paused_public = room.paused_public or room.last_public
            plugin.touch(room.origin)
            plugin.enqueue(room.scope, kind, value, access.player_id, access.player_name, body["id"],
                           result=future, channel="web", expected_revision=body["revision"], room_id=body["room_id"])
        await asyncio.shield(future)
