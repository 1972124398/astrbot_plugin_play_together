"""Optional same-origin H5 service. All gameplay goes through the chat worker."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from .browser_game import checkpoint_depth_ok
from .framework import ActionError, PVP_GAMES, catalog, public_room, pvp_turn_state, room_game
from .games import game_key, choose_game
from .interactive_story import INTERACTIVE_STORIES
from .interop import conversation_key
from .literary_room import LITERARY_PATH, WebLiteraryRoom
from .novel import NOVEL_PATH, WebNovel
from .state import (HISTORY_LIMIT, MULTI_RECORD_FIELDS, RECORD_FIELDS, RECORD_KEYS, Room, WebAccess, clean_seats,
                    history_for as target_history_for, normalize_seat_name, public_seats, record_count, seat_for_player)
from .story_media import IDIOM_PICTURE_PATH, ILLUSTRATION_PATH, WebStoryMedia
from .web_voice import VOICE_PATH, WebVoice, standalone_mode


PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data: blob:; font-src 'self' data: blob:; "
                               "media-src 'self' data: blob:; connect-src 'self'; object-src 'none'; "
                               "base-uri 'self'; frame-ancestors 'none'; form-action 'self'",
}


class _PartyVoice(WebVoice):
    """Voice access control for co-op party tables.

    ``WebVoice.check_player`` assumes a solo room where ``room.player_id`` is
    the only player.  A party has 2-4 seated friends sharing the human side, so
    every seated member may use the in-game mic.  Spectators, shared tickets
    and non-members are rejected, including after the live room moved to
    ``previous`` (where the original check would see no "other player" and let
    any access through).  PvP and solo keep the original rules.
    """

    def check_player(self, access, standalone):
        if access.multi or access.spectator:
            raise ActionError("这桌正在对战，先观战吧。", 403)
        plugin = self.plugin
        room = plugin.state.rooms.get(access.scope)
        if room is not None and room.mode == "party":
            if not (access.player_id and room.is_member(access.player_id)):
                raise ActionError("这桌正在多人同乐，先观战吧。", 403)
            if not self.enabled(standalone) or plugin.closing:
                raise ActionError("小屋语音暂不可用，可以继续打字。", 503)
            return
        if room is None and not standalone and access.player_id:
            # A finished party table is still a shared table: its old seats may
            # talk, but an unseated access must not slip through the solo
            # "no other player" branch.  Standalone voice stays solo-like.
            for origin, target in plugin.state.targets.items():
                if conversation_key(origin) != conversation_key(access.origin):
                    continue
                previous = target.last_room if isinstance(target.last_room, dict) else {}
                if previous.get("party") and seat_for_player(previous.get("seats"), access.player_id, 4) is None:
                    raise ActionError("这桌多人同乐已经结束，先观战吧。", 403)
        return super().check_player(access, standalone)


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
        self.voice = _PartyVoice(self)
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
        router.add_get("/api/games/workshop/{room_id}", self.workshop_page)
        router.add_get("/assets/workshop/{room_id:[0-9a-f]{32}}.js", self.workshop_script)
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
        if path.suffix == ".webmanifest":
            # Some Windows/older Python mimetypes tables lack this suffix.
            return self.http.FileResponse(path, headers={"Content-Type": "application/manifest+json"})
        return self.http.FileResponse(path)

    def workshop_source(self, room_id):
        state = self.plugin.state
        for room in state.rooms.values():
            if room.uid == room_id and room.expires > time.time():
                return room.data.get("workshop_web")
        for target in state.targets.values():
            if target.last_room_id == room_id:
                return target.last_room.get("workshop_web")
        return None

    async def workshop_script(self, request):
        source = self.workshop_source(request.match_info["room_id"])
        if source is None:
            raise self.http.HTTPNotFound()
        # The random room ID addresses code only. Player checkpoints use the authenticated API.
        guard = "if (globalThis.origin !== 'null' || globalThis.location.href !== 'about:srcdoc') throw 'Game frame required';"
        script = guard + "\n" + source["script"]
        return self.http.Response(text=script, content_type="text/javascript")

    async def workshop_page(self, request):
        access = request[self.game_access_key]
        room_id = request.match_info["room_id"]
        room = self.plugin.state.rooms.get(access.scope)
        target = self.last_target(access)
        source = None
        if access.player_id and room and room.uid == room_id and room.player_id == access.player_id and room.expires > time.time():
            source = room.data.get("workshop_web")
        elif access.player_id and target and target.last_room_id == room_id and target.last_player == access.player_id:
            source = target.last_room.get("workshop_web")
        if source is None:
            raise ActionError("这个网页游戏已收起，请重新开局。", 404)
        return self.http.json_response({"html": source["html"]})

    def issue(self, scope, origin, player_id="", player_name="", invitation="", game="", *, standalone=False, multi=False):
        if not self.available:
            raise ActionError(self.availability()["reason"], 503)
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        self.plugin.state.accesses[digest] = WebAccess(scope, origin, player_id, player_name,
                                                      time.time() + self.plugin.setting("save_days", 7, 1, 30) * 86400,
                                                      invitation=invitation, game=game, multi=bool(multi))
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
        digest, access = self.access(request.cookies.get("play_room", ""))
        # A shared join ticket is only ever exchanged for a per-browser seat
        # (or spectator) access in /api/session; it is never an acting identity.
        if access.multi:
            raise ActionError("请从发来的多人大桌共享链接进入，入座后再操作。", 403)
        return digest, access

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
        token = body.get("token")
        _, access = self.access(token)
        if access.multi:
            return await self.join_multi(request, token, access, body.get("client"))
        if not access.player_id:
            room = self.plugin.state.rooms.get(access.scope)
            if (not room or room.phase != "invite" or room.expires <= time.time()
                    or access.invitation != room.uid or room.mode in {"pvp", "party"}):
                raise ActionError("这次邀约已结束，请在原聊天发 /play 获取个人入口。", 401)
            access.player_id = "web:" + secrets.token_hex(12)
            access.player_name = "你"
            await self.plugin.persist()
        return self._session_response(access, token, standalone_mode(request))

    def _session_response(self, access, token, standalone=False):
        response = self.http.json_response(self.snapshot(access, standalone))
        response.set_cookie("play_room", token, httponly=True,
                            secure=urlsplit(self.base_url).scheme == "https", samesite="Strict",
                            path=self.path, max_age=max(1, int(access.expires - time.time())))
        return response

    def _new_browser_access(self, template, player_id, player_name, *, spectator=False, game="", invitation=""):
        """Create a per-browser access (never the shared ticket itself)."""
        access = WebAccess(template.scope, template.origin, player_id, player_name,
                           time.time() + self.plugin.setting("save_days", 7, 1, 30) * 86400,
                           invitation=invitation, game=game, multi=False, spectator=spectator)
        token = secrets.token_urlsafe(32)
        self.plugin.state.accesses[hashlib.sha256(token.encode()).hexdigest()] = access
        return token, access

    @staticmethod
    def _valid_client(value):
        """A browser-supplied stable join id (random, no personal data)."""
        if not isinstance(value, str):
            return ""
        value = value.strip()
        return value if re.fullmatch(r"[A-Za-z0-9_-]{8,80}", value) else ""

    @staticmethod
    def _client_seat_id(room, client):
        """Deterministic per-browser player id (stable across tables/tickets).

        The id is deliberately NOT scoped by the table: the same browser keeps
        one personal id in a conversation, so multi-player records/achievements
        accumulate when that friend plays different games or joins a new table.
        Seat claiming stays per room (the id is looked up in ``room.seats``), so
        reopening/replaying one table is still idempotent and two browsers can
        never share a seat.  Spectators use a different ("watch") derivation.
        """
        digest = hashlib.sha256(f"seat\0{client}".encode()).hexdigest()
        return "web:" + digest[:24]

    @staticmethod
    def _client_watcher_id(room, client):
        digest = hashlib.sha256(f"watch\0{room.ticket_id}\0{client}".encode()).hexdigest()
        return "web:" + digest[:24]

    async def join_multi(self, request, token, ticket, client_id=""):
        """Exchange one shared multi-player ticket for this browser's own seat.

        Seats are assigned in join order and the shared ticket itself is never
        consumed.  Reopening the same shared link in a browser that already
        holds a seat/spectator access for this table reuses that identity.
        Every state check and append happens without an intervening await, so
        two concurrent joins can never both claim the same free seat.
        """
        plugin = self.plugin
        state = plugin.state
        now = time.time()
        cookie = request.cookies.get("play_room", "")
        if cookie and cookie != token:
            try:
                _, existing = self.access(cookie)
            except ActionError:
                existing = None
            room = state.rooms.get(ticket.scope)
            if (existing is not None and not existing.multi and existing.scope == ticket.scope
                    and existing.origin == ticket.origin and existing.expires > now
                    and room is not None and room.mode in {"pvp", "party"} and room.expires > now
                    and room.phase in {"invite", "playing", "paused"}
                    and ticket.invitation == room.ticket_id
                    and ((existing.spectator and existing.invitation == room.ticket_id)
                         or (not existing.spectator and room.is_member(existing.player_id)))):
                return self._session_response(existing, cookie)
        room = state.rooms.get(ticket.scope)
        if (room is None or room.mode not in {"pvp", "party"} or room.phase not in {"invite", "playing", "paused"}
                or room.expires <= now or ticket.invitation != room.ticket_id
                or room.game not in plugin.games()
                or (room.mode == "pvp" and room.game not in PVP_GAMES)):
            raise ActionError("这桌多人游戏已经结束，或已经换成了新的一桌。回聊天重新发 /play_multi（多人大桌）或 /play_party（多人同乐）开一桌吧。", 401)
        client = self._valid_client(client_id)
        seat_pid = self._client_seat_id(room, client) if client else ""
        if client:
            # Same browser + same ticket -> same derived seat identity.  A
            # double click or two tabs arriving before the cookie is written
            # therefore resolve to the SAME seat instead of burning both.
            claimed = next((item for item in room.seats if item["player_id"] == seat_pid), None)
            if claimed is not None:
                new_token, new_access = self._new_browser_access(ticket, seat_pid, claimed["name"], game=room.game)
                plugin.changed()
                await plugin.persist()
                return self._session_response(new_access, new_token)
        # PvP is strictly two seats; a party table seats four friends.
        limit = 4 if room.mode == "party" else 2
        if len(room.seats) < limit:
            used = {seat["seat"] for seat in room.seats}
            seat = next(index for index in range(limit) if index not in used)
            name = f"玩家 {seat + 1}"
            player_id = seat_pid or ("web:" + secrets.token_hex(12))
            new_token, new_access = self._new_browser_access(ticket, player_id, name, game=room.game)
            # No awaits from here to the persisted room update: the seat is
            # claimed atomically even if two browsers post the same ticket.
            room.seats = clean_seats([*room.seats, {"seat": seat, "player_id": player_id, "name": name}], limit)
            if seat == 0:
                room.player_id = player_id
                room.player_name = name
            room.revision += 1
            room.updated = now
            if room.phase == "invite":
                # A fresh seat renews the lobby window, so the last person to
                # join still has a full invitation period to start the match.
                room.expires = now + plugin.setting("invitation_minutes", 5, 1, 30) * 60
            plugin.changed()
            await plugin.persist()
            return self._session_response(new_access, new_token)
        # All seats are full: this browser becomes a read-only spectator.
        # ``invitation`` remembers which table/ticket the watcher belongs to.
        player_id = (self._client_watcher_id(room, client) if client
                     else "web:" + secrets.token_hex(12))
        new_token, new_access = self._new_browser_access(
            ticket, player_id, "旁观者", spectator=True, game=room.game, invitation=room.ticket_id)
        plugin.changed()
        await plugin.persist()
        return self._session_response(new_access, new_token)

    def snapshot(self, access, standalone=False):
        plugin = self.plugin
        room = plugin.state.rooms.get(access.scope)
        target = self.last_target(access)
        games = plugin.games()
        spectator = bool(access.spectator)
        pvp = bool(room and room.mode == "pvp")
        party = bool(room and room.mode == "party")
        table = pvp or party
        my_seat = None
        if table and not access.multi and not spectator and access.player_id:
            my_seat = room.seat_of(access.player_id)
        member = my_seat is not None
        # Solo rooms keep their original single-owner rule; table members are
        # the seats, so other accesses in the same chat are simply lookers-on of
        # the table (hidden, occupied) unless they joined as a watcher.
        owns = member if table else bool(room and access.player_id and room.player_id == access.player_id)
        invited = bool(not table and not spectator and not access.multi and room
                       and not room.player_id and room.phase == "invite"
                       and (access.player_id or access.invitation == room.uid))
        watcher = bool(spectator and table and not access.multi and access.invitation == room.ticket_id)
        visible = owns or invited or watcher

        # Solo previous rule unchanged.  A finished PvP match is shown to both
        # seats and to spectators; seat 1 sees the outcome mirrored so the
        # result bar is from their own perspective.  The stored snapshot is
        # never touched (deep copy first).
        previous = None
        previous_seat = None
        if target and isinstance(target.last_room, dict) and target.last_room.get("game") in games:
            last = target.last_room
            last_party = bool(last.get("party"))
            last_table = bool(last.get("pvp") or last_party)
            if last_table and last.get("id") == target.last_room_id:
                seat_limit = 4 if last_party else 2
                previous_seat = (seat_for_player(last.get("seats"), access.player_id, seat_limit)
                                 if access.player_id else None)
                # A watcher only sees the table/ticket it actually joined; a
                # stale spectator cookie must not read a later table.
                ticket_match = bool(access.invitation and (last.get("ticket") or last.get("id")) == access.invitation)
                if previous_seat is not None or (spectator and ticket_match):
                    previous = copy.deepcopy(last)
                    if last_party:
                        # Party teammates share the same human side: no outcome
                        # mirroring, no seat-vs-seat turn/winner fields.
                        previous.update({
                            "party": True, "pvp": False, "mode": "party",
                            "seats": public_seats(last.get("seats"), 4),
                            "my_seat": None if spectator else previous_seat,
                            "spectator": spectator,
                        })
                    else:
                        previous.update({
                            "pvp": True, "mode": "pvp", "seats": public_seats(last.get("seats")),
                            "my_seat": None if spectator else previous_seat,
                            "spectator": spectator, "my_turn": False, "turn_seat": None,
                            "winner_seat": {"user_won": 0, "bot_won": 1}.get(previous.get("outcome")),
                        })
                        if previous_seat == 1 and not spectator:
                            if previous.get("outcome") == "user_won":
                                previous["outcome"] = "bot_won"
                            elif previous.get("outcome") == "bot_won":
                                previous["outcome"] = "user_won"
                    if not previous.get("ticket"):
                        previous["ticket"] = last.get("ticket") or last.get("id", "")
            elif not spectator and access.player_id and target.last_player == access.player_id:
                previous = last
        if previous and "workshop_web" in previous:
            previous = {key: value for key, value in previous.items() if key != "workshop_web"}
        busy = bool(plugin.queues.get(access.scope) or (access.scope in plugin.workers and not plugin.workers[access.scope].done()))
        # A finished PvP table is still a PvP table: companion voice (and the
        # standalone voice entry) stays off for its seats and watchers even when
        # the live room has already moved to `previous`.
        pvp_table = bool(pvp or (previous is not None and previous.get("pvp")))
        # Party is co-op: companion voice and the standalone voice entry stay
        # available to seated members (watchers / shared tickets still not).
        can_dialogue = bool(access.player_id) and self.voice.enabled(True) and not pvp_table and not spectator and not access.multi
        if standalone:
            can_chat = can_dialogue
        else:
            can_chat = bool(access.player_id) and not spectator and not access.multi and (not room or owns or invited)
        can_archive = bool(not standalone and not spectator and self.literary.peer(access, "room_archive"))

        def with_media(snapshot):
            if snapshot and "workshop_checkpoint" not in snapshot["view"]:
                if snapshot["game"] in INTERACTIVE_STORIES:
                    return {**snapshot, "view": {**snapshot["view"], "can_illustrate": self.story_media.available(access),
                                                  "can_archive": can_archive}}
                if snapshot["game"] == "idiom_picture":
                    problem = self.story_media.picture_problem(access)
                    return {**snapshot, "view": {**snapshot.get("view", {}), "can_illustrate": not problem,
                                                  "picture_problem": problem, "picture_ready": self.story_media.picture_ready(snapshot["id"])}}
            return snapshot

        room_snapshot = None
        if visible and room and not access.multi:
            room_snapshot = public_room(room, plugin.game_registry)
            if pvp:
                info = pvp_turn_state(room, room_snapshot.get("view"))
                room_snapshot.update({
                    "pvp": True, "mode": "pvp", "seats": room.public_seats(),
                    "my_seat": my_seat if member else None,
                    "spectator": bool(spectator),
                    "turn_seat": info["turn_seat"],
                    "my_turn": bool(my_seat is not None and info["turn_seat"] == my_seat),
                    "winner_seat": info["winner_seat"],
                })
            elif party:
                room_snapshot.update({
                    "party": True, "pvp": False, "mode": "party", "seats": room.public_seats(),
                    "my_seat": my_seat if member else None,
                    "spectator": bool(spectator),
                })
            room_snapshot = with_media(room_snapshot)

        if table:
            if member:
                # Members may act in every phase; only a lobby needs enough
                # seats before "start" is offered (2 for PvP, >=2 for party).
                if room.phase == "invite":
                    can_start = len(room.seats) == 2 if pvp else len(room.seats) >= 2
                else:
                    can_start = True
            else:
                can_start = False
        elif room is None:
            can_start = bool(access.player_id or invited) and not spectator and not access.multi
            if previous_seat is not None and previous is not None:
                can_start = not spectator
        else:
            can_start = (bool(access.player_id or invited) and (owns or invited)
                         and not spectator and not access.multi)

        if can_chat:
            if standalone:
                # Dedicated voice page: per-access dialogue, like solo.
                messages = plugin.dialogue(access.origin, access.player_id)
            elif table and room is not None:
                messages = copy.deepcopy(room.messages)
            elif isinstance(previous, dict) and (previous.get("pvp") or previous.get("party")):
                # Finished table: the saved transcript plus any chat this seat
                # had with the companion after the match ended.
                base = copy.deepcopy(previous.get("messages") or [])
                known = {item.get("id") for item in base if isinstance(item, dict)}
                extra = plugin.dialogue(access.origin, access.player_id) or []
                messages = base + [copy.deepcopy(item) for item in extra
                                   if isinstance(item, dict) and item.get("id") not in known]
            else:
                messages = plugin.dialogue(access.origin, access.player_id)
        else:
            messages = []

        # 0.33.0: the web snapshot exposes whether a game supports the PvP
        # ("双人对战") mode.  framework.catalog() itself stays unchanged for
        # other callers; only this HTTP copy gets the extra bool.
        pvp_keys = set(plugin.pvp_games())
        web_games = [{**item, "pvp": item["key"] in pvp_keys} for item in catalog(games, plugin.game_registry)]
        return {"stamp": time.time(), "games": web_games,
                "game_records": self.records_for(access), "game_history": self.history_for(access),
                "player": access.player_name or "你",
                "conversation_id": self.conversation_id(access),
                "suggested_game": access.game if access.game in games else "",
                "room": room_snapshot,
                "previous": with_media(previous), "occupied": bool(room and not visible),
                "busy": busy if not room or owns or invited else False,
                "speaking": bool(plugin.speeches.get(access.scope) and not plugin.speeches[access.scope].done())
                             if owns and not pvp else False,
                "can_start": can_start,
                "can_chat": can_chat, "can_voice": can_chat and self.voice.enabled(standalone) and not pvp_table and not spectator,
                "can_dialogue": can_dialogue,
                "can_novel": bool(access.player_id) and self.novel.enabled and not spectator,
                "can_browse_works": bool(self.novel.enabled and self.literary.peer(access, "room_transfer")) and not spectator,
                "messages": messages,
                "expires": access.expires}

    def last_target(self, access):
        target = self.plugin.result_for(access.origin, access.player_id)
        if target is None and access.player_id:
            target = self.pvp_target_for(access)
        return target

    def pvp_target_for(self, access):
        """Latest finished table (PvP/party) target visible to *access*.

        Non-first seats are not ``target.last_player`` (kept as seat 0 for
        compatibility), and spectators hold their own anonymous id, so they
        need their own lookup.  Visibility always comes from the stored seats.
        """
        if not (access.player_id or access.spectator):
            return None
        conversation = conversation_key(access.origin)
        found = []
        for origin, target in self.plugin.state.targets.items():
            if conversation_key(origin) != conversation:
                continue
            last = target.last_room if isinstance(target.last_room, dict) else {}
            last_party = bool(last.get("party"))
            if not (last.get("pvp") or last_party):
                continue
            if access.spectator:
                # Spectators only follow the shared ticket they joined; seats
                # are bound by their player id.
                if not (access.invitation and (last.get("ticket") or last.get("id")) == access.invitation):
                    continue
            elif seat_for_player(last.get("seats"), access.player_id, 4 if last_party else 2) is None:
                continue
            found.append(target)

        def weight(target):
            last = target.last_room if isinstance(target.last_room, dict) else {}
            updated = last.get("updated", 0)
            if not isinstance(updated, (int, float)) or isinstance(updated, bool):
                updated = 0
            recent = target.recent[-1].get("time", 0) if target.recent and isinstance(target.recent[-1], dict) else 0
            return updated if isinstance(updated, (int, float)) and not isinstance(updated, bool) else 0, recent

        return max(found, key=weight, default=None)

    def records_for(self, access):
        """Return a fresh copy of this player's own footprint in this conversation.

        Records live on ``Target`` objects keyed by origin, and one Target can be
        shared by several players, so never return the raw mapping: scan every
        target of the conversation, pick only ``access.player_id`` and rebuild
        the counters.  A player without a claimed access or without finished
        games gets an empty dict.
        """
        if not access.player_id:
            return {}
        conversation = conversation_key(access.origin)
        merged = {}
        for origin, target in self.plugin.state.targets.items():
            if conversation_key(origin) != conversation:
                continue
            records = target.game_records if isinstance(target.game_records, dict) else {}
            own = records.get(access.player_id)
            if not isinstance(own, dict):
                continue
            for game, stats in own.items():
                if not isinstance(game, str) or not isinstance(stats, dict):
                    continue
                # Every game stat always exposes the 0.32.0 multi-player counters
                # (0 for old saves / solo-only games) so readers never see
                # undefined keys.
                current = merged.setdefault(game, {key: 0 for key in (*RECORD_KEYS, *MULTI_RECORD_FIELDS)})
                for key in (*RECORD_FIELDS, *MULTI_RECORD_FIELDS):
                    current[key] += record_count(stats.get(key))
        for game, current in list(merged.items()):
            current["played"] = sum(current[key] for key in RECORD_FIELDS)
            if not current["played"]:
                merged.pop(game)
        return merged

    def clear_records(self, access):
        """Remove only this player's own footprint and 对局手账 in the conversation.

        Other players (even on a Target shared with this player), the same
        player's records in other conversations, rooms, chat histories and the
        anonymous workshop counters, bests and local favorites are left alone.
        Returns True when at least one counter or history row was removed;
        repeating the call is harmless.
        """
        if not access.player_id:
            return False
        conversation = conversation_key(access.origin)
        removed = False
        for origin, target in self.plugin.state.targets.items():
            if conversation_key(origin) != conversation:
                continue
            records = target.game_records
            if isinstance(records, dict) and access.player_id in records:
                records.pop(access.player_id, None)
                removed = True
            history = target.game_history
            if isinstance(history, dict) and access.player_id in history:
                history.pop(access.player_id, None)
                removed = True
        return removed

    def history_for(self, access):
        """Merge this player's personal 对局手账 across the conversation.

        Returns newest-first rows only for ``access.player_id``; other seats
        and other conversations are never exposed.  Rows are sanitized again
        here, so a hand-edited save or an older server payload cannot break the
        library.
        """
        if not access.player_id:
            return []
        conversation = conversation_key(access.origin)
        merged = []
        for origin, target in self.plugin.state.targets.items():
            if conversation_key(origin) != conversation:
                continue
            merged.extend(target_history_for(target, access.player_id))
        merged.sort(key=lambda item: item.get("time", 0), reverse=True)
        return merged[:HISTORY_LIMIT]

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
        try:
            identifier.encode("utf-8")
        except UnicodeEncodeError:
            raise ActionError("请刷新页面后再试。", 400) from None
        standalone = standalone_mode(request)
        if any(item["id"] == identifier for item in access.receipts):
            # A replayed invite_link keeps returning the SAME shared URL (while
            # it still belongs to the current room/ticket) instead of minting
            # another ticket; all other actions replay as before.
            return self.http.json_response(self._action_response(access, standalone, body, identifier))
        action_name = body.get("action")
        lane = ("chat" if action_name == "chat"
                else "table" if action_name == "create_table"
                else "meta" if action_name in {"invite_link", "rename_seat"} else "game")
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
                    current = self.plugin.state.rooms.get(access.scope)
                    if access.spectator:
                        raise ActionError("这桌正在对战，先观战吧。", 403)
                    if current and current.mode == "pvp":
                        raise ActionError("多人大桌先不用语音，打字聊吧。", 403)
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
        return self.http.json_response(self._action_response(access, standalone, body, identifier))

    def _invite_url_for(self, access, identifier):
        """Stored invite_link URL for *identifier*, only while still valid here.

        The shared ticket follows the table lineage across start/rematch, so a
        URL minted in the lobby stays valid when the same ticket is now playing
        (or rematching): a replay of that action id returns the same URL instead
        of minting a new ticket.  A finished table (no room) or a new table
        (different ticket) never gets the stale URL back.
        """
        entry = (access.invite_urls or {}).get(identifier)
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            return ""
        room = self.plugin.state.rooms.get(access.scope)
        if (room is None or room.mode not in {"pvp", "party"} or room.ticket_id != entry.get("ticket")
                or access.spectator or access.multi or not room.is_member(access.player_id)):
            return ""
        return entry["url"]

    def _action_response(self, access, standalone, body, identifier):
        response = self.snapshot(access, standalone)
        if isinstance(body, dict) and body.get("action") in {"invite_link", "create_table"}:
            url = self._invite_url_for(access, identifier)
            if url:
                response["invite_url"] = url
        return response

    def _done(self, key, task):
        self.pending.pop(key, None)
        if not task.cancelled():
            task.exception()  # retrieve even when the HTTP client disconnected

    async def perform(self, access, body, standalone=False):
        plugin = self.plugin
        if plugin.closing:
            raise ActionError("游戏正在重新整理，稍后刷新就好。", 503)
        # A shared ticket is a join credential, never an acting identity; a
        # spectator is read-only for every action (chat, records, pause, ...).
        if access.multi:
            raise ActionError("请从多人大桌的共享链接进入，入座后再操作。", 403)
        if access.spectator:
            raise ActionError("这桌正在对战，先观战吧。", 403)
        room = plugin.state.rooms.get(access.scope)
        action = body.get("action")
        value = body.get("value", "")
        # 0.33.0 create_table accepts its payload as a JSON string OR a dict.
        if action == "create_table" and isinstance(value, dict):
            value = json.dumps(value, ensure_ascii=False)
        browser_move = action == "move" and room and "workshop_web" in room.data
        if not isinstance(value, str) or len(value) > (12000 if browser_move else 4000):
            raise ActionError("这次输入没有读懂，请再试一次。", 400)
        # Same UTF-8 guard as nicknames: JSON lone surrogates would otherwise
        # reach saved state and make every later persist fail.
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ActionError("这次输入里有无法保存的字符，换一段文字再试吧。", 400) from None
        if action not in {"start", "switch", "again", "move", "hint", "pause", "resume", "concede", "stop", "chat",
                          "clear_records", "invite_link", "rename_seat", "create_table"}:
            raise ActionError("没有找到这一步操作。", 400)
        if standalone and (action != "chat" or not self.voice.enabled(True)):
            raise ActionError("当前入口用于语音对话。", 403)
        if action == "clear_records":
            # Personal bookkeeping, not a room action: it needs no room id or
            # revision and works whether or not someone is at the table.  The
            # target is derived only from the authenticated access, so body
            # fields such as player_id/origin/scope can never widen it.
            if not access.player_id:
                raise ActionError("还没有属于你的战绩。", 403)
            self.clear_records(access)
            plugin.changed()
            return
        if action == "create_table":
            # 0.33.0: start a multi-player lobby straight from the web library.
            # Deliberately handled before any room/previous/table branch: it
            # ignores body.room_id/revision and only needs "no live room here".
            await self._create_table(access, body, value)
            return
        pvp = bool(room and room.mode == "pvp")
        party = bool(room and room.mode == "party")
        table = pvp or party
        seat = room.seat_of(access.player_id) if table else None
        if table:
            if seat is None:
                raise ActionError("这桌正在对战，先观战吧。", 403)
        elif not standalone and room and room.player_id and room.player_id != access.player_id:
            raise ActionError("这里有另一位朋友正在玩，等他们收尾后再来。", 403)
        # 0.32.0 table-management actions: member-only, never game moves.
        if action == "invite_link":
            if not table:
                raise ActionError("只有已入座多人大桌 / 多人同乐的朋友才能重新获取邀请链接。", 403)
            if room.phase not in {"invite", "playing", "paused"}:
                # e.g. the short "ending" window: a ticket minted now would be
                # dead as soon as the finishing room is popped.
                raise ActionError("这局正在收尾，等结果出来后再分享链接吧。", 409)
            if body.get("room_id") != room.uid or body.get("revision") != room.revision:
                raise ActionError("进度刚刚变了，已为你同步，请按当前状态继续。")
            # Mint ONE fresh shared ticket on the CURRENT table's lineage (same
            # scope/origin/ticket/game as the original /play_multi|/play_party
            # link).  Old tickets stay valid; new ones can only join this room.
            url = self.issue(room.scope, room.origin, invitation=room.ticket_id, game=room.game, multi=True)
            urls = dict(access.invite_urls or {})
            urls[body["id"]] = {"url": url, "room_id": room.uid, "ticket": room.ticket_id}
            access.invite_urls = dict(list(urls.items())[-40:])  # same window as receipts
            if room.phase == "invite":
                # A lobby re-send keeps the invitation window open; a running
                # table's idle timeout is never extended by sharing the link.
                now = time.time()
                room.expires = now + plugin.setting("invitation_minutes", 5, 1, 30) * 60
                room.updated = now
            plugin.changed()
            await plugin.persist()
            return
        if action == "rename_seat":
            if not table:
                # A finished table (no live room) still answers its seat members
                # with the "not in the lobby anymore" 409; watchers/strangers 403.
                if room is None:
                    target = self.last_target(access)
                    previous = target.last_room if target and isinstance(target.last_room, dict) else None
                    if (previous and (previous.get("pvp") or previous.get("party"))
                            and seat_for_player(previous.get("seats"), access.player_id,
                                                4 if previous.get("party") else 2) is not None):
                        raise ActionError("开局后就不能改昵称了，等这局结束后再开一桌吧。", 409)
                raise ActionError("只有已入座多人大桌 / 多人同乐的朋友才能改昵称。", 403)
            if room.phase != "invite":
                raise ActionError("开局后就不能改昵称了，等这局结束后再开一桌吧。", 409)
            if body.get("room_id") != room.uid or body.get("revision") != room.revision:
                raise ActionError("进度刚刚变了，已为你同步，请按当前状态继续。")
            name, error = normalize_seat_name(value)
            if error:
                raise ActionError(error, 400)
            if name != room.seat_name(seat):
                for item in room.seats:
                    if item["seat"] == seat:
                        item["name"] = name
                if seat == 0:
                    room.player_name = name
                # The session label follows the new nickname immediately (chat
                # and persona views); already-sent messages keep their old name.
                for other in plugin.state.accesses.values():
                    if (other.scope == room.scope and other.player_id == access.player_id
                            and not other.multi and not other.spectator):
                        other.player_name = name
                room.revision += 1
                room.updated = time.time()
                plugin.changed()
                await plugin.persist()
            return
        if action == "chat":
            if not access.player_id or not value.strip():
                raise ActionError("写点想说的话，我们就能接着聊。", 400)
            plugin.touch(access.origin)
            await plugin.process_chat(access.scope, {"kind": "chat", "text": value, "sender": access.player_id,
                "label": access.player_name, "origin": access.origin, "id": body["id"], "result": None, "channel": "web",
                "voice": body.get("voice") is True, "standalone": standalone})
            return
        if room:
            if (table and body.get("room_id") != room.uid and action in {"again", "start", "switch"}
                    and not (action in {"start", "switch"} and bool(value.strip())
                             and game_key(value, plugin.game_registry) != room.game)
                    and (self._multi_rematch_in_flight(access, room, body)
                         or (action == "start" and self._multi_start_in_flight(access, room, body)))):
                # The other seat already clicked "再来一局" or "开始游戏": the
                # room is now exactly what this request asked for, so it is an
                # idempotent success instead of a stale-room conflict.
                return
            if body.get("room_id") != room.uid:
                raise ActionError("进度刚刚变了，已为你同步，请按当前状态继续。")
            if pvp and room.phase == "invite":
                if action not in {"start", "switch"}:
                    raise ActionError("等两位朋友到齐、开局后再操作。")
                if body.get("revision") != room.revision:
                    raise ActionError("进度刚刚变了，已为你同步，请按当前状态继续。")
                await self._start_pvp_lobby(access, room, body, value)
                return
            if party and room.phase == "invite":
                if action != "start":
                    raise ActionError("等朋友们到齐、开局后再操作；多人同乐大厅不能换游戏。")
                if value and game_key(value, plugin.game_registry) != room.game:
                    raise ActionError("这桌多人同乐的玩法已经定好了。想换玩法，等这局结束或收起后重新发 /play_party。")
                if body.get("revision") != room.revision:
                    raise ActionError("进度刚刚变了，已为你同步，请按当前状态继续。")
                await self._start_party_lobby(access, room, body)
                return
            if action in {"pause", "stop"} and room.phase in {"playing", "paused"}:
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
            if table:
                if action in {"start", "switch", "again"}:
                    raise ActionError("这一局还在进行，接着一起玩吧。" if party else "这一局还在进行，接着下完吧。")
                if action not in {"move", "hint", "resume", "concede"}:
                    raise ActionError("没有找到这一步操作。", 400)
                if pvp and action in {"move", "hint", "concede"}:
                    self._check_pvp_turn(room, seat)
                if party and action in {"move", "hint", "concede"}:
                    self._check_party_can_act(room)
        elif body.get("room_id") is not None:
            target = self.last_target(access)
            previous = target.last_room if target and isinstance(target.last_room, dict) else None
            if previous and (previous.get("pvp") or previous.get("party")) and target.last_room_id == body.get("room_id"):
                # Finished table: every seat (not only seat 0) may rematch or
                # "start" the next round of the same game and lineup.
                limit = 4 if previous.get("party") else 2
                if seat_for_player(previous.get("seats"), access.player_id, limit) is None:
                    raise ActionError("这局已经换过了，请刷新后再来。")
                if body["id"] in (previous.get("requests") or []):
                    return
                if action == "start" and value.strip():
                    # 0.32.0: after the table finished, picking a game from the
                    # (now reachable) library means LEAVING the table: any seat
                    # member starts a fresh SOLO room for that game — even the
                    # same game ("再来一局" is `again`, not `start`).  Spectators
                    # are rejected earlier; non-seats fail the check above.
                    key = game_key(value, plugin.game_registry)
                    if not key or key not in plugin.games():
                        raise ActionError("没有找到这个游戏，选一种已开放的玩法吧。", 400)
                    future = asyncio.get_running_loop().create_future()
                    plugin.create_room(access.scope, access.origin, key, access.player_id, access.player_name,
                                       result=future, channel="web", message_id=body["id"])
                    access.game = ""
                    await asyncio.shield(future)
                    return
                if action not in {"again", "start"}:
                    raise ActionError("这局已经结束，可以再来一局。")
                await self._again_multi(access, target, previous, body)
                return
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
            key = game_key(value, plugin.game_registry) if value else (room.game if room else None)
            if value and not key:
                raise ActionError("没有找到这个游戏，选一种已开放的玩法吧。", 400)
            target = self.last_target(access)
            if not key and action == "again" and target and target.last_player == access.player_id:
                key = target.last_game if target.last_game in plugin.games() else None
            key = key or choose_game(plugin.games(), registry=plugin.game_registry)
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
            if browser_move:
                try:
                    if len(value.encode("utf-8")) > 12000:
                        raise ValueError
                    if not isinstance(event := json.loads(value), dict) or "state" not in event:
                        raise ValueError
                    json.dumps(event["state"], ensure_ascii=False, allow_nan=False).encode("utf-8")
                    if not checkpoint_depth_ok(event["state"]):
                        raise ValueError
                except (ValueError, RecursionError):
                    raise ActionError("网页游戏提交的进度格式不正确。", 400) from None
            if action == "move" and not value.strip():
                raise ActionError("先写一点内容吧。", 400)
            if action == "move" and room.phase == "paused":
                raise ActionError("这局先放着呢，点“继续游戏”再出招。")
            legacy_picture = room.game == "idiom_picture" and "workshop_web" not in room.data
            wants_picture = not self.story_media.picture_problem(access)
            if (action in {"move", "hint", "concede"} and legacy_picture and wants_picture
                    and not self.story_media.picture_ready(room.uid)):
                raise ActionError("请先生成这道题的图片。")
            kind = {"move": "turn"}.get(action, action)
            if kind == "pause":
                room.paused_public = room.paused_public or room.last_public
            plugin.touch(room.origin)
            plugin.enqueue(room.scope, kind, value, access.player_id, access.player_name, body["id"],
                           result=future, channel="web", expected_revision=body["revision"], room_id=body["room_id"])
        await asyncio.shield(future)

    async def _create_table(self, access, body, value):
        """Create a PvP / party lobby from the web game library (0.33.0).

        The caller becomes seat 0 immediately and a fresh shared ticket on the
        new lobby's lineage is issued; the response carries the normal snapshot
        plus top-level ``invite_url``.  No AI/records/bests are touched.  Any
        old ``previous`` result is cleared so an expired lobby never resurrects
        the old table's result; records/bests/recent stay intact.
        """
        plugin = self.plugin
        if not access.player_id:
            raise ActionError("请先从聊天里的游戏入口进入，再来开桌。", 403)
        current = plugin.state.rooms.get(access.scope)
        if current is not None:
            label = "多人同乐" if current.mode == "party" else "多人大桌" if current.mode == "pvp" else "小游戏"
            raise ActionError(f"这张小桌现在有一局{label}在进行，先在游戏页面收尾后再开新桌吧。", 409)
        if isinstance(value, str):
            try:
                payload = json.loads(value)
            except (ValueError, TypeError):
                raise ActionError("开桌方式没有读懂，请再试一次。", 400) from None
        else:
            payload = value
        if not isinstance(payload, dict):
            raise ActionError("开桌方式没有读懂，请再试一次。", 400)
        mode = payload.get("mode")
        if mode not in {"pvp", "party"}:
            raise ActionError("请选择“双人对战”或“多人同乐”来开桌。", 400)
        raw_game = payload.get("game")
        key = game_key(raw_game, plugin.game_registry) if isinstance(raw_game, str) else None
        if not key or key not in plugin.games():
            raise ActionError("没有找到这个游戏，选一种已开放的玩法吧。", 400)
        if mode == "pvp" and key not in plugin.pvp_games():
            raise ActionError("这款游戏不能开双人对战，可以选单人玩或多人同乐。多人大桌支持："
                              + plugin._pvp_games_text() + "。", 400)
        now = time.time()
        minutes = plugin.setting("invitation_minutes", 5, 1, 30)
        lobby = Room(access.scope, access.origin, key, "invite", now, now + minutes * 60,
                     mode=mode, seats=[{"seat": 0, "player_id": access.player_id, "name": "玩家 1"}],
                     player_id=access.player_id, player_name="玩家 1", channel="web")
        lobby.ticket = lobby.uid
        plugin.state.rooms[access.scope] = lobby
        try:
            url = self.issue(access.scope, access.origin, invitation=lobby.ticket_id, game=key, multi=True)
        except ActionError:
            if plugin.state.rooms.get(access.scope) is lobby:
                plugin.state.rooms.pop(access.scope, None)
            raise
        target = plugin.state.targets.get(access.origin)
        if target is not None:
            # A brand-new table hides any older result for this conversation.
            # If the lobby expires or is replaced, the old previous must not
            # come back.  Personal records/bests/recent are not touched.
            target.last_room = {}
            target.last_room_id = ""
            target.last_player = ""
            target.last_result = ""
            target.last_game = ""
            target.ignored = False
        urls = dict(access.invite_urls or {})
        urls[body["id"]] = {"url": url, "room_id": lobby.uid, "ticket": lobby.ticket_id}
        access.invite_urls = dict(list(urls.items())[-40:])
        access.game = ""
        plugin.changed()
        await plugin.persist()

    # ------------------------------------------------------------------ PvP
    def _check_party_can_act(self, room):
        """Party members act for the shared human side, only when allowed.

        Any seated member may operate, but not while paused/over or while the
        companion AI is thinking (queued/worker busy is already rejected by the
        generic busy check before this).  The game engine still validates the
        move itself.
        """
        if room.phase == "paused":
            raise ActionError("这局先放着呢，点“继续游戏”再出招。")
        if room.phase != "playing":
            raise ActionError("这局已经结束，点“再来一局”可以重新开始。")
        ai = self.plugin.ai_tasks.get(room.scope)
        if ai is not None and not ai.done():
            raise ActionError("等伙伴应手后再继续吧。")
        try:
            view = room_game(room, self.plugin.game_registry).public(room.data, "human")
        except Exception:
            view = None
        if isinstance(view, dict) and view.get("next") == "ai":
            raise ActionError("等伙伴应手后再继续吧。")

    def _check_pvp_turn(self, room, seat):
        """Authoritative pre-check used by perform(); process() re-checks."""
        if room.phase == "paused":
            raise ActionError("这局先放着呢，点“继续游戏”再出招。")
        if room.phase != "playing":
            raise ActionError("这局已经结束，点“再来一局”可以重新开始。")
        try:
            view = room_game(room, self.plugin.game_registry).public(room.data, "human")
        except Exception:
            view = None
        info = pvp_turn_state(room, view)
        if info["terminal"] or info["turn_seat"] is None:
            raise ActionError("这局已经结束，点“再来一局”可以重新开始。")
        if info["turn_seat"] != seat:
            raise ActionError(f"还没轮到你，等 {room.seat_name(info['turn_seat'])} 走完这一手。")

    async def _start_pvp_lobby(self, access, room, body, value):
        plugin = self.plugin
        if plugin.state.rooms.get(access.scope) is not room or room.phase != "invite":
            raise ActionError("进度刚刚变了，已为你同步，请按当前状态继续。")
        if len(room.seats) != 2:
            raise ActionError("还差一位朋友，等 TA 加入后再开始。")
        supported = plugin.pvp_games()
        key = room.game
        if value:
            key = game_key(value, plugin.game_registry)
            if not key:
                raise ActionError("没有找到这个游戏。多人大桌目前支持：" + plugin._pvp_games_text() + "。", 400)
        if key not in supported:
            raise ActionError("多人大桌目前支持：" + plugin._pvp_games_text() + "。", 400)
        future = asyncio.get_running_loop().create_future()
        plugin.create_multi_room(access.scope, access.origin, key, room.seats, result=future,
                                 channel="web", message_id=body["id"], ticket=room.ticket_id)
        access.game = ""
        await asyncio.shield(future)

    async def _start_party_lobby(self, access, room, body):
        plugin = self.plugin
        if plugin.state.rooms.get(access.scope) is not room or room.phase != "invite":
            raise ActionError("进度刚刚变了，已为你同步，请按当前状态继续。")
        if len(room.seats) < 2:
            raise ActionError("还差一位朋友，等至少 2 位朋友入座后再开始。")
        key = room.game
        supported = plugin.party_games()
        if key not in supported:
            raise ActionError("这桌的玩法现在没有开放，回聊天重新发 /play_party 开一桌吧。", 400)
        future = asyncio.get_running_loop().create_future()
        plugin.create_party_room(access.scope, access.origin, key, room.seats, result=future,
                                 channel="web", message_id=body["id"], ticket=room.ticket_id)
        access.game = ""
        await asyncio.shield(future)

    async def _again_multi(self, access, target, previous, body):
        """Rematch a finished table (PvP or party) for any of its seats."""
        plugin = self.plugin
        is_party = bool(previous.get("party"))
        mode = "party" if is_party else "pvp"
        limit = 4 if is_party else 2
        seats = clean_seats(previous.get("seats"), limit)
        key = previous.get("game")
        current = plugin.state.rooms.get(access.scope)
        if current is not None:
            if self._multi_rematch_in_flight(access, current, body):
                return
            raise ActionError("进度刚刚变了，已为你同步，请按当前状态继续。")
        if not (isinstance(key, str) and key in plugin.game_registry and key in plugin.games()
                and (is_party or key in PVP_GAMES)):
            hint = "/play_party" if is_party else "/play_multi"
            raise ActionError(f"这个多人游戏现在没有开放，回聊天重新发 {hint} 开一桌吧。", 400)
        contiguous = is_party and [item["seat"] for item in seats] == list(range(len(seats)))
        if (is_party and not (2 <= len(seats) <= 4 and contiguous)) or (not is_party and len(seats) != 2):
            hint = "/play_party" if is_party else "/play_multi"
            raise ActionError(f"这桌的座位信息不完整，回聊天重新发 {hint} 开一桌吧。", 400)
        if seat_for_player(seats, access.player_id, limit) is None:
            raise ActionError("这桌正在对战，先观战吧。", 403)
        future = asyncio.get_running_loop().create_future()
        ticket = previous.get("ticket") or previous.get("id") or ""
        if is_party:
            plugin.create_party_room(access.scope, access.origin, key, seats, result=future,
                                     channel="web", message_id=body["id"], ticket=ticket)
        else:
            plugin.create_multi_room(access.scope, access.origin, key, seats, result=future,
                                     channel="web", message_id=body["id"], ticket=ticket)
        access.game = ""
        await asyncio.shield(future)

    def _multi_start_in_flight(self, access, room, body):
        """True when the lobby start this request wants has already happened.

        A lobby's ticket lineage id *is* the lobby uid, and the new playing room
        keeps that ticket, so a second seat's start that still carries the old
        lobby room_id can be recognised as the same start.  Only ``start`` may
        use this shortcut (a stale "switch/again" must never look successful).
        """
        return (room.mode in {"pvp", "party"} and room.phase in {"playing", "paused"}
                and room.is_member(access.player_id)
                and room.ticket_id == body.get("room_id")
                and room.uid != body.get("room_id"))

    def _multi_rematch_in_flight(self, access, room, body):
        """True when *room* already is the rematch this finished-room "again" wants."""
        if room.mode not in {"pvp", "party"} or room.phase not in {"playing", "paused"}:
            return False
        if not room.is_member(access.player_id):
            return False
        target = self.last_target(access)
        previous = target.last_room if target and isinstance(target.last_room, dict) else None
        last_party = bool(previous and previous.get("party"))
        if not previous or not (previous.get("pvp") or last_party) or target.last_room_id != body.get("room_id"):
            return False
        if room.mode != ("party" if last_party else "pvp"):
            return False
        seats = clean_seats(previous.get("seats"), 4 if last_party else 2)
        if len(seats) < 2 or len(room.seats) != len(seats) or room.game != previous.get("game"):
            return False
        return all(a["seat"] == b["seat"] and a["player_id"] == b["player_id"]
                   for a, b in zip(room.seats, seats))
