"""Authenticated, on-demand illustrations for story chapters and picture puzzles."""

import asyncio
import base64
import binascii
import ipaddress
import json
import os
import re
import tempfile
import time
from collections import OrderedDict
from urllib.parse import urlsplit

import aiohttp

from .framework import ActionError
from .interactive_story import INTERACTIVE_STORIES, bounded_int
from .word_games import IdiomPicture

ILLUSTRATION_PATH = "/api/games/story/illustration"
IDIOM_PICTURE_PATH = "/api/games/idiom-picture/illustration"
MAX_IMAGE = 2 * 1024 * 1024
IMAGE_SIZES = {"方形": (1024, 1024), "横幅": (1536, 1024), "竖幅": (1024, 1536)}
ROOM_ID = re.compile(r"[a-f0-9]{32}")


class PublicResolver(aiohttp.ThreadedResolver):
    async def resolve(self, host, port=0, family=0):
        addresses = await super().resolve(host, port, family)
        if not addresses or any(not public_ip(ipaddress.ip_address(item["host"])) for item in addresses):
            raise OSError("Invalid image host")
        return addresses


def public_ip(address):
    return address.is_global and not address.is_multicast


def http_url(value):
    try:
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password:
            return parsed
    except ValueError:
        pass
    return None


async def bounded_response(response, limit):
    if response.status != 200:
        raise ActionError(f"生图服务返回 HTTP {response.status}，请检查地址、模型与密钥。", 502)
    result = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        result.extend(chunk)
        if len(result) > limit:
            raise ActionError("生图服务返回的图片过大。", 502)
    return bytes(result)


async def download_image(url, backend):
    parsed = http_url(url)
    if not parsed:
        raise ActionError("生图服务返回了不可用的图片地址。", 502)
    same_origin = (parsed.scheme, parsed.netloc) == (backend.scheme, backend.netloc)
    if same_origin:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, allow_redirects=False) as response:
                return await bounded_response(response, MAX_IMAGE)
    if parsed.scheme != "https":
        raise ActionError("生图服务返回了不可用的图片地址。", 502)
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        address = None
    if address is not None and not public_ip(address):
        raise ActionError("生图服务返回了不可用的图片地址。", 502)
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=PublicResolver())) as session:
        async with session.get(url, allow_redirects=False) as response:
            return await bounded_response(response, MAX_IMAGE)


def encode_image(image):
    if len(image) > MAX_IMAGE:
        raise ActionError("生图服务返回的图片过大。", 502)
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        kind = "png"
    elif image.startswith(b"\xff\xd8\xff"):
        kind = "jpeg"
    elif image.startswith(b"RIFF") and image[8:12] == b"WEBP":
        kind = "webp"
    else:
        raise ActionError("生图服务未返回 PNG、JPEG 或 WebP 图片。", 502)
    return f"data:image/{kind};base64,{base64.b64encode(image).decode('ascii')}"


class WebStoryMedia:
    def __init__(self, service):
        self.service = service
        self.cache = OrderedDict()
        self.active = {}
        self.picture_dir = service.plugin.store.path.parent / "idiom-pictures"
        self.last_picture_cleanup = 0

    async def stop(self):
        tasks = list(self.active.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.cache.clear()

    def options(self):
        value = self.service.plugin.config.get("painting")
        return value if isinstance(value, dict) else {}

    @property
    def enabled(self):
        options = self.options()
        backend = options.get("backend")
        return bool(str(options.get("base_url") or "").strip() and
                    (backend == "Stable Diffusion WebUI" or
                     (backend == "OpenAI 兼容" and str(options.get("model") or "").strip())))

    def literary_renderer(self, access, *, strict=False):
        if access.player_id and self.options().get("backend") == "文学艺术":
            peer = self.service.plugin.literary_peer(access.origin, "room_models")
            config = getattr(peer, "config", {})
            if "绘画" in config.get("kinds", ["绘画"]):
                if strict:
                    if config.get("painting", {}).get("backend") in {"阿里云百炼", "OpenAI 兼容", "Stable Diffusion WebUI"}:
                        return getattr(peer, "companion_room_puzzle_image", None)
                else:
                    return getattr(peer, "companion_room_illustration", None)
        return None

    def available(self, access, *, strict=False):
        return self.enabled or bool(self.literary_renderer(access, strict=strict))

    def picture_ready(self, room_id):
        return bool(ROOM_ID.fullmatch(room_id) and (self.picture_dir / f"{room_id}.image").is_file())

    def saved_picture(self, room_id):
        try:
            path = self.picture_dir / f"{room_id}.image"
            with path.open("rb") as stream:
                return encode_image(stream.read(MAX_IMAGE + 1))
        except FileNotFoundError:
            return ""

    def save_picture(self, room_id, raw):
        self.picture_dir.mkdir(exist_ok=True)
        fd, path = tempfile.mkstemp(dir=self.picture_dir)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
            os.replace(path, self.picture_dir / f"{room_id}.image")
        finally:
            if os.path.exists(path):
                os.unlink(path)
        now = time.time()
        if now - self.last_picture_cleanup >= 3600:
            self.last_picture_cleanup = now
            for image in self.picture_dir.glob("*.image"):
                try:
                    if image.stat().st_mtime < now - 30 * 86400:
                        image.unlink()
                except OSError:
                    continue

    def picture_problem(self, access):
        if self.available(access, strict=True):
            return ""
        if self.options().get("backend") == "文学艺术":
            return "请在私聊启用文学艺术 0.3.7 或更新版本，并选用外接绘画模型。"
        return "请在「故事与成语图片生成」配置生图接口和模型。"

    def chapter(self, access, room_id, index):
        if not access.player_id or not isinstance(room_id, str) or type(index) is not int or index < 0:
            raise ActionError("请选择当前故事里的章节。", 400)
        room = self.service.plugin.state.rooms.get(access.scope)
        if (room and room.uid == room_id and room.player_id == access.player_id
                and room.game in INTERACTIVE_STORIES and "workshop_web" not in room.data):
            data = room.data
        else:
            target = self.service.last_target(access)
            previous = target.last_room if target and target.last_player == access.player_id else {}
            if (previous.get("id") != room_id or previous.get("game") not in INTERACTIVE_STORIES
                    or "chapters" not in previous.get("view", {})):
                raise ActionError("这个章节已无法访问。", 404)
            data = previous["view"]
        chapters = data.get("chapters", [])
        if index >= len(chapters):
            raise ActionError("这个章节还没有写好。", 404)
        return data.get("premise", ""), chapters[index]

    async def state(self, request):
        access = request[self.service.game_access_key]
        room_id = request.query.get("room")
        raw_index = request.query.get("chapter", "")
        index = int(raw_index) if raw_index.isascii() and raw_index.isdecimal() and len(raw_index) <= 3 else -1
        self.chapter(access, room_id, index)
        image = self.cache.get((room_id, index))
        return self.service.http.json_response({"image": image or "", "enabled": self.available(access)})

    async def action(self, request):
        access = request[self.service.game_access_key]
        if request.content_type != "application/json":
            raise ActionError("请从故事页生成插图。", 415)
        body = await request.json()
        if not isinstance(body, dict):
            raise ActionError("请选择当前故事里的章节。", 400)
        room_id, index = body.get("room"), body.get("chapter")
        premise, chapter = self.chapter(access, room_id, index)
        prompt = (f"为小说绘制一张插图。故事设定：{premise[:400]}。本章《{chapter['title']}》：{chapter['text'][-1500:]}。"
                  "选择有代表性的一个镜头，画面内不绘制文字。")
        image = await self.render_image(request, (room_id, index), prompt, lambda: self.chapter(access, room_id, index))
        return self.service.http.json_response({"image": image})

    def picture_room(self, access, room_id, create=False):
        if not access.player_id or not isinstance(room_id, str) or not ROOM_ID.fullmatch(room_id):
            raise ActionError("请选择当前词题。", 400)
        room = self.service.plugin.state.rooms.get(access.scope)
        if (room and room.uid == room_id and room.player_id == access.player_id
                and room.game == "idiom_picture" and "workshop_web" not in room.data):
            if create and room.phase != "playing":
                raise ActionError("请继续答题后再生成图片。", 409)
            return room
        target = self.service.last_target(access)
        previous = target.last_room if target and target.last_player == access.player_id else {}
        if (not create and previous.get("id") == room_id and previous.get("game") == "idiom_picture"
                and "workshop_checkpoint" not in previous.get("view", {})):
            return None
        raise ActionError("这个词题已无法访问。", 404)

    async def picture_state(self, request):
        access = request[self.service.game_access_key]
        room_id = request.query.get("room")
        self.picture_room(access, room_id)
        return self.service.http.json_response({"image": self.saved_picture(room_id)})

    async def picture_action(self, request):
        access = request[self.service.game_access_key]
        if request.content_type != "application/json":
            raise ActionError("请从答题页生成图片。", 415)
        body = await request.json()
        if not isinstance(body, dict):
            raise ActionError("请选择当前词题。", 400)
        room_id = body.get("room")
        room = self.picture_room(access, room_id, create=True)
        prompt = IdiomPicture.illustration_prompt(room.data)
        image = await self.render_image(request, (room_id, "idiom"), prompt,
                                        lambda: self.picture_room(access, room_id), strict=True)
        return self.service.http.json_response({"image": image})

    async def render_image(self, request, key, prompt, check_current, *, strict=False):
        access = request[self.service.game_access_key]
        if strict and (saved := self.saved_picture(key[0])):
            return saved
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        if strict and (problem := self.picture_problem(access)):
            raise ActionError(problem, 409)
        if not self.available(access, strict=strict):
            raise ActionError("请先在「故事与成语图片生成」中配置后端与模型。", 409)
        if access.scope in self.active or len(self.active) >= 4:
            raise ActionError("还有插图正在生成，稍等片刻再试。", 409)
        self.active[access.scope] = asyncio.current_task()
        try:
            style = str(self.options().get("style") or "").strip()[:350]
            raw = await self.generate(f"{prompt}画风：{style}。" if style else prompt, access, strict=strict)
            image = encode_image(raw)
            _, current_access = self.service.authenticate(request)
            if current_access is not access:
                raise ActionError("邀请已失效，请从原聊天重新进入。", 401)
            check_current()
            if strict:
                self.save_picture(key[0], raw)
                return image
            self.cache[key] = image
            while len(self.cache) > 8:
                self.cache.popitem(last=False)
            return image
        except ActionError:
            raise
        except (aiohttp.ClientError, OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, binascii.Error) as error:
            raise ActionError("图片没有生成。请检查生图服务，稍后可以重试。", 502) from error
        finally:
            self.active.pop(access.scope, None)

    async def generate(self, prompt, access, *, strict=False):
        options = self.options()
        limit = bounded_int(options.get("timeout_seconds"), 90, 15, 150)
        if options.get("backend") == "文学艺术":
            renderer = self.literary_renderer(access, strict=strict)
            if not renderer:
                raise ActionError("请在原私聊开启文学艺术的绘画联动。", 409)
            try:
                async with asyncio.timeout(limit):
                    return await renderer(access.origin, access.player_id, prompt)
            except Exception:
                raise ActionError("文学艺术未能返回插图，请检查绘画后端再重试。", 502) from None
        base = str(options.get("base_url") or "").strip().rstrip("/")
        parsed = http_url(base)
        if not parsed or parsed.query or parsed.fragment:
            raise ActionError("请填写有效的 HTTP(S) 生图接口地址。", 409)
        width, height = IMAGE_SIZES.get(options.get("shape"), IMAGE_SIZES["横幅"])
        key = str(options.get("api_key") or "").strip()
        headers, auth = {}, None
        webui = options.get("backend") == "Stable Diffusion WebUI"
        if webui:
            suffix = "/sdapi/v1/txt2img"
            payload = {"prompt": prompt, "steps": 24, "width": width // 2, "height": height // 2}
            if ":" in key:
                auth = aiohttp.BasicAuth(*key.split(":", 1))
        else:
            suffix = "/images/generations"
            payload = {"prompt": prompt, "model": str(options["model"]).strip(), "size": f"{width}x{height}", "n": 1}
            if key:
                headers["Authorization"] = f"Bearer {key}"
        url = base if base.endswith(suffix) else base + suffix
        async with asyncio.timeout(limit):
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json=payload, headers=headers, auth=auth, allow_redirects=False) as response:
                    result = json.loads(await bounded_response(response, MAX_IMAGE * 3 // 2))
            if webui:
                return base64.b64decode(result["images"][0].rsplit(",", 1)[-1], validate=True)
            image = result["data"][0]
            if image.get("b64_json"):
                return base64.b64decode(image["b64_json"], validate=True)
            return await download_image(image["url"], parsed)
