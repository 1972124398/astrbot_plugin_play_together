"""End-to-end: browser HTTP -> cloud WS -> local plugin -> actual game worker."""

import asyncio
import importlib.util
import io
import json
import sys
import unittest
import uuid
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
CLOUD = Path(__file__).resolve().parents[2] / "astrbot-play-together-relay/server.py"
AVAILABLE = CLOUD.is_file() and all(importlib.util.find_spec(name) is not None for name in ("astrbot", "aiohttp"))
if AVAILABLE:
    import aiohttp
    from aiohttp.test_utils import TestServer
    import test_plugin as fixtures
    from astrbot_plugin_play_together.state import Store
    from astrbot_plugin_play_together.web_voice import VOICE_PATH
    spec = importlib.util.spec_from_file_location("play_together_cloud_test", CLOUD)
    cloud = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cloud)

KEY = "test-cloud-relay-key-more-than-32-chars"


@unittest.skipUnless(AVAILABLE, "Requires SDK, aiohttp and the sibling relay source")
class CloudRelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = fixtures.PluginTests()
        await self.fixture.asyncSetUp()
        self.addAsyncCleanup(self.fixture.asyncTearDown)
        self.plugin = self.fixture.plugin
        self.cloud_app = cloud.create_app(KEY)
        self.server = TestServer(self.cloud_app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.url = str(self.server.make_url(""))
        self.plugin.config.update(web_enabled=True, web_port=0, web_relay_url=self.url, web_relay_key=KEY,
                                  web_host="127.0.0.1", web_public_url="http://unused-lan-address:8765")

        async def game_route(request):
            access = request[self.plugin.web.game_access_key]
            return aiohttp.web.json_response({"player": access.game, "path": request.raw_path,
                                              "value": await request.text()}, headers={"ETag": '"puzzle-1"'})

        register = self.plugin.web.register_routes

        def register_with_game(router):
            register(router)
            router.add_patch("/api/games/puzzle/level", game_route)

        with patch.object(self.plugin.web, "register_routes", register_with_game):
            await self.plugin.web.start()
        await self.connected()
        self.client = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
        self.addAsyncCleanup(self.client.close)
        self.link = await self.plugin.room_link(self.fixture.event("陪我玩五子棋"), "gomoku")
        async with self.client.post(self.url + "/api/session", json={"token": urlsplit(self.link).fragment},
                                    headers={"Origin": self.url}) as response:
            self.assertEqual(response.status, 200, await response.text())
            self.assertTrue(response.cookies["play_room"]["httponly"])
            self.initial = await response.json()

    async def connected(self):
        for _ in range(200):
            ws = self.cloud_app[cloud.RELAY].ws
            if self.plugin.web.available and ws is not None and not ws.closed:
                return
            await asyncio.sleep(.02)
        self.fail("Local plugin did not connect to relay: " + str(self.plugin.web.availability()))

    async def state(self):
        async with self.client.get(self.url + "/api/state") as response:
            self.assertEqual(response.status, 200, await response.text())
            return await response.json()

    async def action(self, action, value="", body=None):
        if body is None:
            state = await self.state()
            room = state["room"] or state["previous"]
            body = {"id": uuid.uuid4().hex, "action": action, "value": value,
                    "room_id": room["id"] if room else None, "revision": room["revision"] if state["room"] else None}
        async with self.client.post(self.url + "/api/action", json=body, headers={"Origin": self.url}) as response:
            self.assertEqual(response.status, 200, await response.text())
            return await response.json(), body

    async def test_cloud_invitation_static_assets_chat_and_real_game_actions(self):
        self.assertTrue(self.link.startswith(self.url + "/#"))
        self.assertEqual(self.initial["suggested_game"], "gomoku")
        async with self.client.get(self.url + "/assets/games/gomoku.js") as response:
            self.assertEqual(response.status, 200)
            self.assertIn("export function render", await response.text())
        await self.action("start", "number")
        self.plugin.state.rooms[self.fixture.origin].data["answer"] = 17
        chatted, _ = await self.action("chat", "云端也能边玩边聊吧？")
        self.assertEqual(chatted["room"]["view"]["chances_left"], 6)
        moved, body = await self.action("move", "12")
        self.assertEqual(moved["room"]["view"]["range"], [13, 30])
        duplicate, _ = await self.action("move", body=body)
        self.assertEqual(duplicate["room"]["view"]["chances_left"], 5)
        finished, _ = await self.action("move", "17")
        self.assertEqual(finished["previous"]["outcome"], "user_won")
        self.assertFalse(self.fixture.messages)

    @unittest.skipUnless(AVAILABLE and hasattr(cloud, "GAME_API_HEADER"), "Requires relay with game API support")
    async def test_voice_upload_and_reply_traverse_the_relay_once(self):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(bytes(64000))
        audio = buffer.getvalue()
        reply_path = Path(self.fixture.folder.name, "reply.wav")
        reply_path.write_bytes(audio)

        async def recognize(path):
            self.assertEqual(Path(path).read_bytes(), audio)
            return "十二"

        stt = AsyncMock(side_effect=recognize)
        tts = AsyncMock(return_value=str(reply_path))
        self.fixture.context.get_using_stt_provider_async = AsyncMock(return_value=SimpleNamespace(get_text=stt))
        self.fixture.context.get_using_tts_provider_async = AsyncMock(return_value=SimpleNamespace(get_audio=tts))
        await self.action("start", "number")
        async with self.client.get(self.url + VOICE_PATH) as response:
            self.assertEqual(response.status, 200)
            settings = await response.json()
        self.assertTrue(settings["listen"] and settings["speak"])
        identifier = uuid.uuid4().hex
        for part, start in enumerate(range(0, len(audio), settings["part_size"])):
            chunk = audio[start:start + settings["part_size"]]
            async with self.client.put(self.url + VOICE_PATH, data=chunk,
                                       params={"id": identifier, "part": str(part), "size": str(len(audio))},
                                       headers={"Origin": self.url}) as response:
                self.assertEqual(response.status, 204, await response.text())
        body = {"action": "chat", "id": identifier, "voice": True}
        state, _ = await self.action("chat", body=body)
        await self.action("chat", body=body)
        self.assertEqual(state["room"]["view"]["chances_left"], 6)
        self.assertEqual([item["text"] for item in state["messages"] if item.get("request_id") == identifier], ["十二"])
        self.assertEqual(sum(item.get("voice", False) for item in state["messages"]), 2)
        stt.assert_awaited_once()
        self.assertFalse(Path(stt.call_args.args[0]).exists())
        self.fixture.context.get_using_stt_provider_async.assert_awaited_with(umo=self.fixture.origin)
        self.plugin.runtime.view.assert_awaited_with(self.fixture.origin, "person", "person", use_chat_provider=True)
        async with self.client.post(self.url + VOICE_PATH, json={"id": identifier}) as response:
            self.assertEqual(response.status, 200, await response.text(errors="replace"))
            self.assertTrue(response.content_type.startswith("audio/"))
            self.assertEqual(await response.read(), audio)
        self.fixture.context.get_using_tts_provider_async.assert_awaited_with(umo=self.fixture.origin)
        tts.assert_awaited_once()
        self.assertFalse(self.fixture.messages)

    async def test_relay_disconnect_reconnect_keeps_room_cookie_and_saved_progress(self):
        await self.action("start", "number")
        self.plugin.state.rooms[self.fixture.origin].data["answer"] = 30
        before, _ = await self.action("move", "12")
        await self.plugin.persist()
        await self.cloud_app[cloud.RELAY].ws.close(code=1001, message=b"test reconnect")
        for _ in range(100):
            if not self.plugin.web.relay.connected:
                break
            await asyncio.sleep(.01)
        await self.connected()
        self.plugin.state = Store(self.fixture.folder.name).load()
        after = await self.state()
        self.assertEqual(after["room"]["id"], before["room"]["id"])
        self.assertEqual(after["room"]["view"], before["room"]["view"])
        self.assertEqual(self.plugin.state.rooms[self.fixture.origin].data["answer"], 30)
        await self.action("pause")
        self.assertEqual((await self.state())["room"]["phase"], "paused")

    async def test_cloud_never_exposes_local_dashboard_and_rejects_cross_origin(self):
        async with self.client.get(self.url + "/api/v1/plugins") as response:
            self.assertEqual(response.status, 404)
        async with self.client.post(self.url + "/api/action", json={}, headers={"Origin": "http://foreign.invalid"}) as response:
            self.assertEqual(response.status, 403)
        async with aiohttp.ClientSession(trust_env=False) as stranger:
            async with stranger.get(self.url + "/api/state") as response:
                self.assertEqual(response.status, 401)

    async def test_cloud_headers_survive_relay_and_block_cross_site_fetch(self):
        async with self.client.get(self.url + "/") as response:
            self.assertEqual(response.status, 200)
            self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        async with self.client.get(self.url + "/api/state", headers={"Sec-Fetch-Site": "cross-site"}) as response:
            self.assertEqual(response.status, 403)
        self.assertTrue((await self.state())["can_chat"])

    @unittest.skipUnless(AVAILABLE and hasattr(cloud, "GAME_API_HEADER"), "Requires relay with game API support")
    async def test_game_endpoint_and_asset_http_semantics(self):
        from yarl import URL

        path = "/api/games/puzzle/level?tag=a%2Bb&tag=c"
        target = URL(self.url + path, encoded=True)
        async with self.client.patch(target, data="第二关", headers={"Origin": self.url}) as response:
            self.assertEqual(response.status, 200, await response.text())
            self.assertEqual(await response.json(), {"player": "gomoku", "path": path, "value": "第二关"})
            self.assertEqual(response.headers["ETag"], '"puzzle-1"')
        async with self.client.patch(target, headers={"Origin": "https://foreign.invalid"}) as response:
            self.assertEqual(response.status, 403)
        async with aiohttp.ClientSession() as stranger:
            async with stranger.patch(target, cookies={"play_room": "invalid"}) as response:
                self.assertEqual(response.status, 401)
        async with self.client.get(self.url + "/api/games/puzzle/missing") as response:
            self.assertEqual(response.status, 404)

        asset = self.url + "/assets/app.js"
        async with self.client.head(asset) as response:
            self.assertEqual(response.status, 200)
            self.assertGreater(int(response.headers["Content-Length"]), 10)
            self.assertEqual(await response.read(), b"")
            etag = response.headers["ETag"]
        async with self.client.get(asset, headers={"If-None-Match": etag}) as response:
            self.assertEqual(response.status, 304)
        async with self.client.get(asset, headers={"Range": "bytes=0-9"}) as response:
            self.assertEqual(response.status, 206)
            self.assertTrue(response.headers["Content-Range"].startswith("bytes 0-9/"))
            self.assertEqual(len(await response.read()), 10)

    async def test_cloud_process_restart_keeps_local_room_and_browser_session(self):
        await self.action("start", "number")
        self.plugin.state.rooms[self.fixture.origin].data["answer"] = 30
        before, _ = await self.action("move", "12")
        port = self.server.port
        await self.server.close()
        self.cloud_app = cloud.create_app(KEY)
        self.server = TestServer(self.cloud_app, port=port)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        await self.connected()
        after = await self.state()
        self.assertEqual(after["room"]["id"], before["room"]["id"])
        self.assertEqual(after["room"]["view"], before["room"]["view"])
        self.assertEqual(after["room"]["view"]["chances_left"], 5)
