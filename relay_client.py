"""Outbound reverse HTTP connection to the optional, self-hosted relay."""

import asyncio
import base64
import json
from http.cookies import SimpleCookie
from urllib.parse import unquote, urlsplit, urlunsplit

import aiohttp
from yarl import URL


GAME_API_PREFIX = "/api/games/"
GAME_API_HEADER = "X-Play-Relay-Game-API"
LEGACY_PATHS = {"/", "/api/session", "/api/state", "/api/action"}
LEGACY_METHODS = {"GET", "HEAD", "POST"}
GAME_API_METHODS = LEGACY_METHODS | {"PUT", "PATCH", "DELETE"}
REQUEST_HEADERS = {
    "accept", "accept-language", "content-type", "origin", "sec-fetch-site", "range",
    "if-range", "if-match", "if-none-match", "if-modified-since", "if-unmodified-since",
}
RESPONSE_HEADERS = {
    "content-type", "content-encoding", "content-language", "content-disposition", "set-cookie",
    "cache-control", "referrer-policy", "etag", "last-modified", "accept-ranges", "content-range",
    "allow", "retry-after",
}


def game_target(target, method):
    if not isinstance(target, str):
        raise ValueError("Invalid relay target")
    raw_path = target.partition("?")[0]
    path = unquote(raw_path, errors="strict")
    if (not raw_path.startswith("/") or "#" in target or "//" in path or "\\" in path
            or any(part in {".", ".."} for part in path.split("/"))
            or any(ord(char) < 32 or ord(char) == 127 for char in target + path)):
        raise ValueError("Invalid relay target")
    if path.startswith(GAME_API_PREFIX) and len(path) > len(GAME_API_PREFIX):
        allowed = method in GAME_API_METHODS
    else:
        allowed = (path in LEGACY_PATHS or path.startswith("/assets/")) and method in LEGACY_METHODS
    if not allowed:
        raise ValueError("Unsupported game request")


class RelayClient:
    def __init__(self, service, public_url, key, local_url):
        self.service = service
        self.public_url, self.key, self.local_url = public_url, key, local_url
        self.connected = False
        self.last_error = ""
        self.task = None
        self.requests = set()

    def start(self):
        self.task = asyncio.create_task(self.run(), name="play-together-relay")

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.connected = False
        for task in list(self.requests):
            task.cancel()
        await asyncio.gather(*self.requests, return_exceptions=True)
        self.requests.clear()

    async def forward(self, session, ws, packet):
        identifier = packet.get("id")
        path, method = packet.get("path", ""), packet.get("method", "")
        try:
            game_target(path, method)
            incoming = packet.get("headers", {})
            headers = {name: value for name, value in incoming.items() if name.lower() in REQUEST_HEADERS}
            cookies = SimpleCookie()
            cookies.load(next((value for name, value in incoming.items() if name.lower() == "cookie"), ""))
            if "play_room" in cookies:
                headers["Cookie"] = cookies["play_room"].OutputString()
            body = base64.b64decode(packet.get("body", ""), validate=True)
            async with session.request(method, URL(self.local_url + path, encoded=True), headers=headers, data=body,
                                       allow_redirects=False) as response:
                payload = await response.read()
                allowed_headers = RESPONSE_HEADERS | {"content-length"} if method == "HEAD" else RESPONSE_HEADERS
                result = {"id": identifier, "status": response.status,
                          "headers": [[name, value] for name, value in response.headers.items()
                                      if name.lower() in allowed_headers],
                          "body": base64.b64encode(payload).decode("ascii")}
        except asyncio.CancelledError:
            raise
        except Exception:
            result = {"id": identifier, "status": 503, "headers": [["Content-Type", "application/json"]],
                      "body": base64.b64encode(json.dumps({"error": "游戏小屋暂时没有接上，进度还在，稍后重试就好。"}, ensure_ascii=False).encode()).decode()}
        if not ws.closed:
            try:
                await ws.send_json(result)
            except (ConnectionError, RuntimeError):
                pass

    async def run(self):
        from astrbot.api import logger
        parts = urlsplit(self.public_url)
        url = urlunsplit(("wss" if parts.scheme == "https" else "ws", parts.netloc,
                          parts.path.rstrip("/") + "/_relay/connect", "", ""))
        delay = 1
        while True:
            try:
                timeout = aiohttp.ClientTimeout(total=185, sock_connect=10)
                async with aiohttp.ClientSession(timeout=timeout, auto_decompress=False, trust_env=False,
                                                 headers={"Accept-Encoding": "identity"},
                                                 cookie_jar=aiohttp.DummyCookieJar()) as session:
                    async with session.ws_connect(url, headers={"Authorization": "Bearer " + self.key,
                                                               GAME_API_HEADER: "1"},
                                                  heartbeat=20, max_msg_size=16 * 1024 * 1024) as ws:
                        self.connected, self.last_error, delay = True, "", 1
                        logger.info("Play Together cloud relay connected")
                        async for message in ws:
                            if message.type == aiohttp.WSMsgType.TEXT:
                                packet = json.loads(message.data)
                                task = asyncio.create_task(self.forward(session, ws, packet), name="play-together-relay-request")
                                self.requests.add(task)
                                task.add_done_callback(self.requests.discard)
                            elif message.type == aiohttp.WSMsgType.ERROR:
                                break
            except asyncio.CancelledError:
                raise
            except Exception as error:
                name = type(error).__name__
                if name != self.last_error:
                    logger.info("Play Together relay will reconnect (%s)", name)
                self.last_error = name
            finally:
                self.connected = False
                for task in list(self.requests):
                    task.cancel()
                await asyncio.gather(*self.requests, return_exceptions=True)
                self.requests.clear()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 15)
