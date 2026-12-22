"""End-to-end: browser HTTP -> cloud WS -> local plugin -> actual game worker."""

import asyncio
import importlib.util
import io
import json
import re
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
    from astrbot_plugin_play_together.browser_game import BrowserGame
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

    async def client_state(self, client):
        async with client.get(self.url + "/api/state") as response:
            self.assertEqual(response.status, 200, await response.text())
            return await response.json()

    async def client_action(self, client, action, value="", body=None):
        """Per-cookie action helper for multi-player tables through the real relay."""
        if body is None:
            state = await self.client_state(client)
            room = state["room"] or state["previous"]
            body = {"id": uuid.uuid4().hex, "action": action, "value": value,
                    "room_id": room["id"] if room else None,
                    "revision": state["room"]["revision"] if state.get("room") else None}
        async with client.post(self.url + "/api/action", json=body,
                               headers={"Origin": self.url}) as response:
            raw = await response.read()
            try:
                data = json.loads(raw)
            except ValueError:
                data = {"_raw": raw[:300].decode("utf-8", "replace")}
            return response.status, data, body

    async def relay_login(self, client, token, client_id):
        async with client.post(self.url + "/api/session", json={"token": token, "client": client_id}) as response:
            data = await response.json()
            self.assertEqual(response.status, 200, data)
            self.assertTrue(response.cookies["play_room"]["httponly"])
            self.assertEqual(response.cookies["play_room"]["path"], "/")
            return data, response.cookies["play_room"]

    async def test_workshop_browser_game_loads_and_saves_through_relay(self):
        key = "studio_timer"
        first = {"name": "定时接力", "description": "计时挑战", "html": "<button>开始</button>",
                 "script": "document.body.dataset.edition = 'one';"}
        self.plugin.workshop.overrides[key] = BrowserGame(first, 1)
        started, _ = await self.action("start", key)
        room = started["room"]
        room_id = room["id"]
        self.assertEqual(room["view"]["edition"], 1)
        self.assertNotIn("workshop_web", room)
        async with self.client.get(f"{self.url}/api/games/workshop/{room_id}") as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(await response.json(), {"html": first["html"]})
        async with aiohttp.ClientSession() as guest:
            async with guest.get(f"{self.url}/api/games/workshop/{room_id}") as response:
                self.assertEqual(response.status, 401)
        saved, _ = await self.action("move", json.dumps({"state": {"score": 8}}))
        self.assertEqual(saved["room"]["view"]["workshop_checkpoint"], {"score": 8})
        await self.action("pause")
        resumed, _ = await self.action("resume")
        self.assertEqual(resumed["room"]["view"]["workshop_checkpoint"], {"score": 8})
        self.plugin.workshop.overrides[key] = BrowserGame({**first, "script": "/* version two */"}, 2)
        async with self.client.get(f"{self.url}/assets/workshop/{room_id}.js") as response:
            self.assertEqual(response.status, 200)
            self.assertIn(first["script"], await response.text())
        finished, _ = await self.action("move", json.dumps({"state": {"score": 12}, "finished": True}))
        self.assertEqual(finished["previous"]["outcome"], "web_finished")
        self.assertNotIn("workshop_web", finished["previous"])
        async with self.client.get(f"{self.url}/api/games/workshop/{room_id}") as response:
            self.assertEqual(response.status, 200)
        replay, _ = await self.action("again", key)
        self.assertEqual(replay["room"]["view"]["edition"], 2)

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

    async def test_sudoku_expert_large_public_and_set_travel_through_relay(self):
        from astrbot_plugin_play_together.sudoku import DIFFICULTIES

        started, _ = await self.action("start", "sudoku")
        self.assertEqual(started["room"]["game"], "sudoku")
        self.assertEqual(started["room"]["script"], "games/sudoku.js")
        self.assertEqual(started["room"]["view"]["difficulty"], "classic")

        switched, _ = await self.action("move", json.dumps({"action": "level", "value": "expert"}))
        view = switched["room"]["view"]
        self.assertEqual(switched["room"]["phase"], "playing")
        self.assertEqual((view["difficulty"], view["rows"], view["cols"], view["size"]),
                         ("expert", 9, 9, 9))
        self.assertEqual((view["box_rows"], view["box_cols"]), (3, 3))
        self.assertEqual((view["total"], view["filled"], view["empty"], view["clues"]),
                         (81, 25, 56, 25))
        self.assertEqual((view["status"], view["started"], view["difficulty_locked"]),
                         ("ready", False, False))
        self.assertEqual([len(view[key]) for key in ("puzzle", "board", "given")], [81, 81, 81])
        self.assertEqual([item["id"] for item in view["difficulties"]], list(DIFFICULTIES))
        self.assertNotIn("solution", view)
        view_bytes = len(json.dumps(view, ensure_ascii=False).encode("utf-8"))
        self.assertGreater(view_bytes, 1500)

        # The large state response arrives whole through the relay, with an
        # explicit length and a complete expert board (no truncation).
        async with self.client.get(self.url + "/api/state", params={"since": ""}) as response:
            raw = await response.read()
            self.assertEqual(response.status, 200, raw[:300])
            content_length = response.headers.get("Content-Length")
            if content_length is not None:
                self.assertEqual(int(content_length), len(raw))
            self.assertGreater(len(raw), view_bytes)
            polled = json.loads(raw)
        self.assertEqual(polled["room"]["id"], switched["room"]["id"])
        self.assertEqual(polled["room"]["view"], view)
        self.assertEqual(polled["game_records"], {})
        version = polled["state_id"]
        async with self.client.get(self.url + "/api/state", params={"since": version}) as response:
            self.assertEqual(response.status, 200)
            brief = await response.json()
        self.assertEqual(set(brief), {"unchanged", "state_id", "stamp"})
        self.assertTrue(brief["unchanged"])
        self.assertEqual(brief["state_id"], version)

        room = self.plugin.state.rooms[self.fixture.origin]
        index = view["board"].index(0)
        self.assertFalse(view["given"][index])
        row, col = divmod(index, 9)
        value = room.data["solution"][index]
        moved, _ = await self.action("move", json.dumps({
            "action": "set", "row": row, "col": col, "value": value}))
        moved_view = moved["room"]["view"]
        self.assertEqual(moved["room"]["id"], switched["room"]["id"])
        self.assertEqual((moved_view["filled"], moved_view["empty"]), (26, 55))
        self.assertEqual((moved_view["attempts"], moved_view["mistakes"], moved_view["wrong"]),
                         (1, 0, []))
        self.assertEqual((moved_view["status"], moved_view["started"]), ("playing", True))
        self.assertTrue(moved_view["undo_available"])
        self.assertEqual(moved_view["board"][index], value)
        self.assertEqual(moved_view["last_move"],
                         {"kind": "set", "row": row, "col": col, "value": value})
        self.assertEqual(moved_view["last_event"]["type"], "set")
        self.assertEqual(moved_view["puzzle"], view["puzzle"])
        self.assertEqual(moved_view["given"], view["given"])
        self.assertEqual(moved_view["board"],
                         [value if position == index else cell
                          for position, cell in enumerate(view["board"])])
        self.assertEqual(len(moved_view["board"]), 81)
        # The local authoritative public view and the relayed copy agree.
        expected = self.plugin.game_registry["sudoku"].public(
            self.plugin.state.rooms[self.fixture.origin].data)
        self.assertEqual({key: item for key, item in moved_view.items() if key != "elapsed"},
                         {key: item for key, item in expected.items() if key != "elapsed"})
        self.assertEqual(moved["game_records"], {})

        # A real action changes state_id; the poll still carries game_records.
        async with self.client.get(self.url + "/api/state", params={"since": version}) as response:
            self.assertEqual(response.status, 200)
            updated = await response.json()
        self.assertNotIn("unchanged", updated)
        self.assertNotEqual(updated["state_id"], version)
        self.assertEqual(updated["game_records"], {})
        self.assertEqual(updated["room"]["view"]["filled"], 26)
        self.assertEqual(updated["room"]["view"]["board"][index], value)

        # The big board and the accepted move survive a persist + reload.
        await self.plugin.persist()
        self.plugin.state = Store(self.fixture.folder.name).load()
        restored = await self.state()
        restored_view = restored["room"]["view"]
        self.assertEqual(restored["room"]["id"], switched["room"]["id"])
        self.assertEqual(restored["game_records"], {})
        for key in ("difficulty", "rows", "cols", "puzzle", "given", "board", "filled",
                    "empty", "attempts", "mistakes", "last_move", "status"):
            self.assertEqual(restored_view[key], moved_view[key], key)

    async def test_link_match_classic_board_and_pair_removal_survive_relay(self):
        from astrbot_plugin_play_together.link_game import find_pairs

        started, _ = await self.action("start", "link_match")
        self.assertEqual(started["room"]["game"], "link_match")
        self.assertEqual(started["room"]["script"], "games/link-match.js")
        view = started["room"]["view"]
        self.assertEqual((view["difficulty"], view["rows"], view["cols"]), ("classic", 8, 8))
        self.assertEqual((view["remaining"], view["total_pairs"], view["pairs_left"],
                          view["matched_pairs"], view["moves"]), (64, 32, 32, 0, 0))
        self.assertIsNone(view["selected"])
        self.assertEqual([len(row) for row in view["grid"]], [8] * 8)
        self.assertEqual(sum(1 for row in view["grid"] for cell in row if cell), 64)
        self.assertNotIn("solution", view)
        self.assertGreater(len(json.dumps(view, ensure_ascii=False).encode("utf-8")), 1000)

        pairs = find_pairs(view["grid"])
        self.assertTrue(pairs)
        pair = pairs[0]
        (first_row, first_col), (second_row, second_col) = pair["coordinates"]
        selected, _ = await self.action("move", json.dumps({
            "action": "pick", "row": first_row, "col": first_col}))
        selected_view = selected["room"]["view"]
        self.assertEqual(selected_view["selected"], {"row": first_row, "col": first_col})
        self.assertEqual((selected_view["moves"], selected_view["remaining"]), (0, 64))
        self.assertEqual(selected_view["last_event"]["type"], "select")

        removed, _ = await self.action("move", json.dumps({
            "action": "pick", "row": second_row, "col": second_col}))
        moved = removed["room"]["view"]
        self.assertEqual((moved["remaining"], moved["pairs_left"], moved["matched_pairs"],
                          moved["moves"]), (62, 31, 1, 1))
        self.assertIsNone(moved["selected"])
        self.assertEqual((moved["grid"][first_row][first_col],
                          moved["grid"][second_row][second_col]), (0, 0))
        event = moved["last_event"]
        self.assertIn(event["type"], ("remove", "auto_shuffle"))
        self.assertEqual(event["coordinates"],
                         [[first_row, first_col], [second_row, second_col]])
        self.assertEqual(event["symbol"], pair["symbol"])
        self.assertEqual(event["turns"], pair["turns"])
        self.assertEqual(moved["status"], "playing")
        self.assertEqual([len(row) for row in moved["grid"]], [8] * 8)
        expected = self.plugin.game_registry["link_match"].public(
            self.plugin.state.rooms[self.fixture.origin].data)
        self.assertEqual({key: item for key, item in moved.items() if key != "elapsed"},
                         {key: item for key, item in expected.items() if key != "elapsed"})

        # Persist + reload keeps the 8x8 board and the removed pair.
        await self.plugin.persist()
        self.plugin.state = Store(self.fixture.folder.name).load()
        restored = await self.state()
        restored_view = restored["room"]["view"]
        self.assertEqual(restored["room"]["id"], removed["room"]["id"])
        self.assertEqual(restored["game_records"], {})
        for key in ("difficulty", "rows", "cols", "grid", "remaining", "pairs_left",
                    "matched_pairs", "moves", "selected", "status", "last_event"):
            self.assertEqual(restored_view[key], moved[key], key)

    async def test_multi_pvp_shared_link_seats_turns_and_again_through_relay(self):
        """Real relay: /play_multi shared cloud link -> 2 seats + spectator -> turns -> rematch."""
        results = [item async for item in self.plugin.play_multi(self.fixture.event("/play_multi 五子棋"), "五子棋")]
        text = "\n".join(item.get_plain_text() if hasattr(item, "get_plain_text") else str(item)
                         for item in results)
        match = re.search(r"https?://[^\s\"'<>]+/#[A-Za-z0-9_\-]+", text)
        self.assertIsNotNone(match, text)
        link = match.group(0)
        self.assertTrue(link.startswith(self.url + "/#"), link)
        self.assertNotIn("127.0.0.1", link.removeprefix(self.url))
        token = urlsplit(link).fragment
        lobby = self.plugin.state.rooms[self.fixture.origin]
        self.assertEqual((lobby.mode, lobby.phase, lobby.game), ("pvp", "invite", "gomoku"))
        _, shared = self.plugin.web.access(token)
        self.assertTrue(shared.multi)
        self.assertEqual((shared.player_id, shared.invitation, shared.game), ("", lobby.uid, "gomoku"))

        c0 = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
        c1 = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
        c2 = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
        for client in (c0, c1, c2):
            self.addAsyncCleanup(client.close)

        # Seat 0 joins through the real relay; its cookie is a per-browser seat cookie
        # under the cloud URL (path "/", httponly) and is reusable.
        s0, cookie0 = await self.relay_login(c0, token, "relay-seat-zero")
        self.assertEqual(cookie0["path"], "/")
        self.assertEqual((s0["room"]["pvp"], s0["room"]["mode"], s0["room"]["my_seat"]),
                         (True, "pvp", 0))
        self.assertEqual(len(s0["room"]["seats"]), 1)
        self.assertFalse(s0["room"]["spectator"])
        self.assertFalse(s0["room"]["my_turn"])
        self.assertFalse(s0["can_start"])
        s0_again, _ = await self.relay_login(c0, token, "relay-seat-zero")
        self.assertEqual((s0_again["room"]["my_seat"], len(s0_again["room"]["seats"])), (0, 1))
        self.assertEqual(len(self.plugin.state.rooms[self.fixture.origin].seats), 1)

        # Only one seat: start is rejected through the relay, lobby stays intact.
        status, data, _ = await self.client_action(c0, "start", "gomoku")
        self.assertEqual(status, 409, data)
        self.assertIn("还差一位朋友", data["error"])
        self.assertEqual(self.plugin.state.rooms[self.fixture.origin].phase, "invite")
        self.assertEqual(len(self.plugin.state.rooms[self.fixture.origin].seats), 1)

        # Seat 1 joins; a third browser is a read-only spectator. All cookies are
        # under the cloud base URL and only distinct browsers hold seats.
        s1, cookie1 = await self.relay_login(c1, token, "relay-seat-one")
        self.assertEqual((s1["room"]["my_seat"], len(s1["room"]["seats"]), s1["can_start"]), (1, 2, True))
        s2, cookie2 = await self.relay_login(c2, token, "relay-watch-three")
        self.assertEqual((cookie1["path"], cookie2["path"], cookie2["httponly"]), ("/", "/", True))
        self.assertEqual((s2["room"]["my_seat"], s2["room"]["spectator"], s2["can_start"]),
                         (None, True, False))
        self.assertFalse(s2["room"]["my_turn"])
        self.assertEqual(len(self.plugin.state.rooms[self.fixture.origin].seats), 2)
        live0 = await self.client_state(c0)
        self.assertEqual((live0["room"]["my_seat"], live0["room"]["turn_seat"]), (0, None))
        self.assertFalse(live0["room"]["spectator"])
        self.assertFalse(live0["occupied"])

        # Seat 1 starts the pvp match through the relay; the new match is PvP and
        # turns over to seat 0, while the spectator remains read-only.
        status, started, _ = await self.client_action(c1, "start", "gomoku")
        self.assertEqual(status, 200, started)
        room = started["room"]
        self.assertEqual((room["pvp"], room["mode"], room["phase"], len(room["seats"])),
                         (True, "pvp", "playing", 2))
        self.assertNotEqual(room["id"], lobby.uid)
        self.assertEqual((room["my_seat"], room["my_turn"], room["turn_seat"]), (1, False, 0))
        match_id = room["id"]
        s0_live = await self.client_state(c0)
        self.assertEqual((s0_live["room"]["my_turn"], s0_live["room"]["turn_seat"]), (True, 0))
        s2_live = await self.client_state(c2)
        self.assertEqual((s2_live["room"]["spectator"], s2_live["room"]["my_turn"],
                          s2_live["room"]["turn_seat"]), (True, False, 0))

        # Wrong seat and spectator moves are rejected through the relay without state.
        before = self.plugin.state.rooms[self.fixture.origin]
        status, data, _ = await self.client_action(c1, "move", json.dumps({"x": 7, "y": 7}))
        self.assertEqual(status, 409, data)
        self.assertIn("还没轮到你", data["error"])
        status, data, _ = await self.client_action(c2, "move", json.dumps({"x": 7, "y": 7}))
        self.assertEqual(status, 403, data)
        self.assertIn("观战", data["error"])
        self.assertIs(self.plugin.state.rooms[self.fixture.origin], before)
        self.assertEqual(before.data["moves"], [])

        # Seat 0 moves through the relay; turn flips to seat 1.
        status, moved0, _ = await self.client_action(c0, "move", json.dumps({"x": 7, "y": 7}))
        self.assertEqual(status, 200, moved0)
        self.assertEqual((moved0["room"]["view"]["next"], moved0["room"]["view"]["move_count"]), ("ai", 1))
        self.assertEqual((moved0["room"]["my_turn"], moved0["room"]["turn_seat"]), (False, 1))
        s1_live = await self.client_state(c1)
        self.assertEqual((s1_live["room"]["my_turn"], s1_live["room"]["view"]["board"][7][7]), (True, 1))
        # Any seat may pause/resume; seat 0 still cannot move twice out of turn.
        status, data, _ = await self.client_action(c1, "pause")
        self.assertEqual(status, 200, data)
        status, data, _ = await self.client_action(c1, "resume")
        self.assertEqual(status, 200, data)
        status, data, _ = await self.client_action(c0, "move", json.dumps({"x": 8, "y": 7}))
        self.assertEqual(status, 409, data)
        self.assertEqual(self.plugin.state.rooms[self.fixture.origin].data["moves"],
                         [{"x": 7, "y": 7, "color": 1}])

        # Seat 1 answers through the relay; turn returns to seat 0.
        status, moved1, _ = await self.client_action(c1, "move", json.dumps({"x": 0, "y": 0}))
        self.assertEqual(status, 200, moved1)
        self.assertEqual((moved1["room"]["view"]["next"], moved1["room"]["view"]["move_count"]), ("human", 2))
        self.assertEqual((moved1["room"]["view"]["board"][0][0], moved1["room"]["my_turn"],
                          moved1["room"]["turn_seat"]), (2, False, 0))
        self.assertTrue((await self.client_state(c0))["room"]["my_turn"])

        # Spectators cannot write anything through the relay and see a read-only feed.
        status, data, _ = await self.client_action(c2, "hint")
        self.assertEqual(status, 403, data)
        self.assertIn("先观战", data["error"])
        for action, value in (("pause", ""), ("stop", ""), ("concede", ""), ("chat", "旁观点赞")):
            status, data, _ = await self.client_action(c2, action, value)
            self.assertEqual(status, 403, (action, data))
        self.assertEqual(len(self.plugin.state.rooms[self.fixture.origin].data["moves"]), 2)
        self.assertEqual((await self.client_state(c2))["messages"], [])

        # Seat 0 concedes through the relay: both records and previous perspectives
        # arrive over the relay, and seat 1 can start a rematch through it too.
        status, done, _ = await self.client_action(c0, "concede")
        self.assertEqual(status, 200, done)
        self.assertIsNone(done["room"])
        self.assertEqual(done["previous"]["outcome"], "bot_won")
        self.assertEqual((done["previous"]["pvp"], done["previous"]["my_seat"]), (True, 0))
        s1_done = await self.client_state(c1)
        s2_done = await self.client_state(c2)
        self.assertEqual((s1_done["previous"]["outcome"], s1_done["previous"]["my_seat"]), ("user_won", 1))
        self.assertEqual((s2_done["previous"]["outcome"], s2_done["previous"]["my_seat"]), ("bot_won", None))
        self.assertTrue(s2_done["previous"]["pvp"])
        self.assertEqual(s1_done["game_records"]["gomoku"],
                         {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0,
                          "pvp_played": 1, "pvp_wins": 1, "pvp_losses": 0, "pvp_draws": 0,
                          "party_played": 0, "party_wins": 0, "party_losses": 0,
                          "party_draws": 0, "party_completed": 0})
        s0_done = await self.client_state(c0)
        self.assertEqual(s0_done["game_records"]["gomoku"],
                         {"played": 1, "wins": 0, "losses": 1, "draws": 0, "completed": 0,
                          "pvp_played": 1, "pvp_wins": 0, "pvp_losses": 1, "pvp_draws": 0,
                          "party_played": 0, "party_wins": 0, "party_losses": 0,
                          "party_draws": 0, "party_completed": 0})
        status, again, _ = await self.client_action(c1, "again", "gomoku")
        self.assertEqual(status, 200, again)
        new_room = again["room"]
        self.assertEqual((new_room["pvp"], new_room["phase"], new_room["game"], len(new_room["seats"])),
                         (True, "playing", "gomoku", 2))
        self.assertNotEqual(new_room["id"], match_id)
        self.assertEqual((new_room["my_seat"], new_room["my_turn"]), (1, False))
        self.assertTrue((await self.client_state(c0))["room"]["my_turn"])

    async def test_party_shared_link_four_seats_and_coop_guess_through_relay(self):
        """Real relay: /play_party 猜数字 -> 4 seats + 5th spectator -> coop guesses."""
        results = [item async for item in self.plugin.play_party(self.fixture.event("/play_party 猜数字"), "猜数字")]
        text = "\n".join(item.get_plain_text() if hasattr(item, "get_plain_text") else str(item)
                         for item in results)
        match = re.search(r"https?://[^\s\"'<>]+/#[A-Za-z0-9_\-]+", text)
        self.assertIsNotNone(match, text)
        link = match.group(0)
        self.assertTrue(link.startswith(self.url + "/#"), link)
        token = urlsplit(link).fragment
        lobby = self.plugin.state.rooms[self.fixture.origin]
        self.assertEqual((lobby.mode, lobby.phase, lobby.game), ("party", "invite", "number"))
        _, shared = self.plugin.web.access(token)
        self.assertTrue(shared.multi)
        self.assertEqual((shared.player_id, shared.invitation), ("", lobby.ticket_id))

        clients = [aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
                   for _ in range(5)]
        for client in clients:
            self.addAsyncCleanup(client.close)
        p0 = clients[0]
        s0, cookie0 = await self.relay_login(p0, token, "relay-party-zero")
        self.assertEqual((s0["room"]["party"], s0["room"]["mode"], s0["room"]["my_seat"]),
                         (True, "party", 0))
        self.assertFalse(s0["room"].get("pvp"))
        self.assertFalse(s0["room"]["spectator"])
        self.assertEqual(len(s0["room"]["seats"]), 1)
        self.assertFalse(s0["can_start"])
        self.assertFalse(s0["occupied"])
        self.assertTrue(s0["can_chat"])
        self.assertEqual(cookie0["path"], "/")

        # One seat is not enough for a party table.
        status, data, _ = await self.client_action(p0, "start", "")
        self.assertEqual(status, 409, data)
        self.assertIn("还差一位朋友", data["error"])
        self.assertEqual(self.plugin.state.rooms[self.fixture.origin].phase, "invite")

        # Seats 1-3 plus a fifth-browser spectator all join through the real relay.
        joined = [s0]
        for index in range(1, 4):
            state, cookie = await self.relay_login(clients[index], token, f"relay-party-{index}")
            joined.append(state)
            self.assertEqual((state["room"]["party"], state["room"]["my_seat"], state["room"]["spectator"]),
                             (True, index, False))
            self.assertEqual(cookie["path"], "/")
            self.assertTrue(state["can_start"])
        spectator, watch_cookie = await self.relay_login(clients[4], token, "relay-party-watch")
        self.assertEqual((watch_cookie["path"], watch_cookie["httponly"]), ("/", True))
        self.assertEqual((spectator["room"]["party"], spectator["room"]["spectator"],
                          spectator["room"]["my_seat"], spectator["can_start"], spectator["can_chat"]),
                         (True, True, None, False, False))
        self.assertFalse(spectator["room"].get("pvp"))
        self.assertFalse(spectator["occupied"])
        seats = self.plugin.state.rooms[self.fixture.origin].seats
        self.assertEqual([seat["seat"] for seat in seats], [0, 1, 2, 3])
        self.assertEqual([seat["name"] for seat in seats], ["玩家 1", "玩家 2", "玩家 3", "玩家 4"])
        names = (await self.client_state(p0))["room"]["seats"]
        self.assertEqual([item["name"] for item in names], ["玩家 1", "玩家 2", "玩家 3", "玩家 4"])

        # Any party member (seat 2 here) may start the co-op table.
        status, started, _ = await self.client_action(clients[2], "start", "")
        self.assertEqual(status, 200, started)
        room = started["room"]
        self.assertEqual((room["party"], room["mode"], room["phase"], room["game"], len(room["seats"])),
                         (True, "party", "playing", "number", 4))
        self.assertFalse(room.get("pvp"))
        self.assertEqual(room["my_seat"], 2)
        match_id = room["id"]
        self.assertNotEqual(match_id, lobby.uid)
        self.assertEqual((await self.client_state(p0))["room"]["view"]["range"], [1, 30])
        self.assertTrue((await self.client_state(clients[4]))["room"]["spectator"])

        # Any member can submit a real guess. 猜数字 is a pure engine (no AI turn),
        # so both seat 0 and seat 3 take one guess each through the relay.
        secret = self.plugin.state.rooms[self.fixture.origin].data["answer"]
        initial_view = (await self.client_state(p0))["room"]["view"]
        low, high = initial_view["range"]
        # Choose a safe miss that keeps the remaining range non-single.
        guess0 = high if low == secret else low
        status, guessed0, _ = await self.client_action(p0, "move", str(guess0))
        self.assertEqual(status, 200, guessed0)
        view0 = guessed0["room"]["view"]
        self.assertEqual((view0["range"], view0["chances_left"], view0["attempts"]),
                         (([guess0 + 1, high] if guess0 < secret else [low, guess0 - 1]),
                          initial_view["chances_left"] - 1, initial_view["attempts"]))
        self.assertEqual(guessed0["room"]["party"], True)
        self.assertFalse(guessed0["room"].get("pvp"))
        self.assertNotIn("answer", view0)

        low1, high1 = (await self.client_state(clients[3]))["room"]["view"]["range"]
        guess3 = high1 if low1 == secret else low1
        status, guessed3, _ = await self.client_action(clients[3], "move", str(guess3))
        self.assertEqual(status, 200, guessed3)
        view3 = guessed3["room"]["view"]
        self.assertEqual((view3["range"], view3["chances_left"], view3["attempts"]),
                         (([guess3 + 1, high1] if guess3 < secret else [low1, guess3 - 1]),
                          initial_view["chances_left"] - 2, initial_view["attempts"]))
        self.assertEqual((await self.client_state(p0))["room"]["view"]["range"], view3["range"])
        self.assertEqual((await self.client_state(p0))["room"]["view"]["chances_left"],
                         initial_view["chances_left"] - 2)

        # Spectators stay read-only through the relay and see no member chat feed.
        before_moves = self.plugin.state.rooms[self.fixture.origin].data["attempts"]
        for action, value in (("move", "1"), ("hint", ""), ("pause", ""), ("stop", ""),
                              ("concede", ""), ("chat", "旁观也来猜")):
            status, data, _ = await self.client_action(clients[4], action, value)
            self.assertEqual(status, 403, (action, data))
        self.assertEqual(self.plugin.state.rooms[self.fixture.origin].data["attempts"], before_moves)
        self.assertEqual((await self.client_state(clients[4]))["messages"], [])
        self.assertEqual((await self.client_state(p0))["room"]["id"], match_id)

    async def test_number_bomb_safe_guess_and_ai_reply_travel_through_relay(self):
        """Real relay: start number_bomb -> safe range guess -> AI answers after delay."""
        started, _ = await self.action("start", "number_bomb")
        room = started["room"]
        self.assertEqual((room["game"], room["script"]), ("number_bomb", "games/number-bomb.js"))
        view = room["view"]
        self.assertEqual(view["guess_count"], 0)
        self.assertEqual(view["range"], [view["low"], view["high"]])
        self.assertNotIn("bomb", view)
        bomb = self.plugin.state.rooms[self.fixture.origin].data["bomb"]
        low, high = view["range"]
        guess = high if low == bomb else low
        safe_result = "safe-high" if guess > bomb else "safe-low"
        expected_range = [low, guess - 1] if guess > bomb else [guess + 1, high]

        guessed, _ = await self.action("move", str(guess))
        after = guessed["room"]
        self.assertIsNotNone(after)
        after_view = after["view"]
        self.assertEqual((after_view["low"], after_view["high"]), tuple(expected_range))
        self.assertEqual(after_view["guess_count"], 1)
        self.assertEqual(after_view["history"][-1]["guess"], guess)
        self.assertEqual(after_view["history"][-1]["result"], safe_result)
        self.assertEqual((after_view["status"], after_view["next"]), ("playing", "ai"))
        self.assertNotIn("bomb", after_view)

        # The solo AI partner answers after ai_delay; that updated state also has
        # to arrive through the relay (or the round may legitimately end on a hit).
        ai_seen = False
        for _ in range(160):
            state = await self.state()
            room_now = state.get("room")
            if room_now is None:
                previous = state.get("previous") or {}
                self.assertEqual(previous.get("game"), "number_bomb")
                self.assertIsNotNone(previous.get("id"))
                ai_seen = True
                break
            current = room_now.get("view") or {}
            if current.get("guess_count", 0) >= 2:
                self.assertEqual(current["history"][-1]["seat"], 1)
                self.assertNotIn("bomb", current)
                if current.get("status") == "playing":
                    self.assertEqual(current["next"], "human")
                ai_seen = True
                break
            await asyncio.sleep(0.05)
        self.assertTrue(ai_seen, "AI reply did not arrive through the relay")
        # The finished wake_ai task may briefly remain in ai_tasks until its done
        # callback runs; no AI task may still be running after its reply arrived.
        self.assertTrue(all(task.done() for task in self.plugin.ai_tasks.values()))

    async def test_memory_duel_matching_pair_travels_through_relay(self):
        """Real relay: start memory_duel, flip a hidden matching pair, score and keep turn."""
        started, _ = await self.action("start", "memory_duel")
        room = started["room"]
        self.assertEqual((room["game"], room["script"]), ("memory_duel", "games/memory-duel.js"))
        view = room["view"]
        self.assertEqual((len(view["cards"]), view["pairs_found"], view["pairs_left"]), (16, 0, 8))
        self.assertEqual(view["scores"], {"human": 0, "ai": 0})
        self.assertEqual((view["next"], view["status"]), ("human", "playing"))
        self.assertTrue(all(card["state"] == "hidden" and card["symbol"] is None for card in view["cards"]))
        deck = self.plugin.state.rooms[self.fixture.origin].data["cards"]
        indices = {}
        for index, symbol in enumerate(deck):
            indices.setdefault(symbol, []).append(index)
        first, second = next(pair for pair in indices.values() if len(pair) == 2)
        self.assertEqual(deck[first], deck[second])

        # First flip via relay: only that card is revealed; turn stays with the human.
        picked, _ = await self.action("move", json.dumps({"index": first}))
        first_view = picked["room"]["view"]
        self.assertEqual(first_view["open"], [first])
        self.assertEqual((first_view["cards"][first]["state"], first_view["cards"][first]["symbol"]),
                         ("open", deck[first]))
        self.assertEqual(sum(1 for card in first_view["cards"] if card["symbol"] is not None), 1)
        self.assertEqual((first_view["flips"], first_view["moves"], first_view["scores"]),
                         (1, 0, {"human": 0, "ai": 0}))
        self.assertEqual(first_view["next"], "human")
        self.assertEqual(self.plugin.ai_tasks, {})

        # Second flip matches: one point, both cards visible/matched, same side moves again.
        matched, _ = await self.action("move", json.dumps({"index": second}))
        scored = matched["room"]["view"]
        self.assertEqual((scored["pairs_found"], scored["pairs_left"], scored["moves"], scored["flips"]),
                         (1, 7, 1, 2))
        self.assertEqual(scored["scores"], {"human": 1, "ai": 0})
        self.assertEqual((scored["next"], scored["status"], scored["open"]), ("human", "playing", []))
        self.assertEqual((scored["matched"][first], scored["matched"][second]), (True, True))
        self.assertTrue(all(scored["cards"][index]["state"] == "matched"
                            for index in (first, second)))
        visible = [index for index, card in enumerate(scored["cards"]) if card["symbol"] is not None]
        self.assertEqual(sorted(visible), sorted([first, second]))
        self.assertEqual(scored["last_event"]["type"], "match")
        self.assertEqual(self.plugin.ai_tasks, {})
        # The updated public state is readable again through the relay.
        live = (await self.state())["room"]["view"]
        self.assertEqual((live["scores"], live["pairs_found"], live["next"]),
                         ({"human": 1, "ai": 0}, 1, "human"))

    async def test_pvp_invite_link_and_rename_seat_through_relay(self):
        """Real relay: refreshed lobby re-issues a cloud invite link, renames seats,
        keeps old/new tickets and spectators on the same table."""
        results = [item async for item in self.plugin.play_multi(self.fixture.event("/play_multi 五子棋"), "五子棋")]
        text = "\n".join(item.get_plain_text() if hasattr(item, "get_plain_text") else str(item)
                         for item in results)
        match = re.search(r"https?://[^\s\"'<>]+/#[A-Za-z0-9_\-]+", text)
        self.assertIsNotNone(match, text)
        token = urlsplit(match.group(0)).fragment
        lobby = self.plugin.state.rooms[self.fixture.origin]
        c0 = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
        c1 = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
        c2 = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
        c3 = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
        for client in (c0, c1, c2, c3):
            self.addAsyncCleanup(client.close)
        s0, _ = await self.relay_login(c0, token, "rename-seat-zero")
        s1, _ = await self.relay_login(c1, token, "rename-seat-one")
        self.assertEqual((s0["room"]["my_seat"], s1["room"]["my_seat"]), (0, 1))
        self.assertEqual(len(self.plugin.state.rooms[self.fixture.origin].seats), 2)

        # Refreshed seat member asks for a fresh invite link: cloud base URL,
        # fresh reusable shared ticket, same ticket lineage/table.
        status, invited, invited_body = await self.client_action(c0, "invite_link")
        self.assertEqual(status, 200, invited)
        invite_url = invited.get("invite_url")
        self.assertIsInstance(invite_url, str)
        self.assertTrue(invite_url.startswith(self.url + "/#"), invite_url)
        new_token = urlsplit(invite_url).fragment
        self.assertNotEqual(new_token, token)
        _, new_shared = self.plugin.web.access(new_token)
        self.assertTrue(new_shared.multi)
        self.assertEqual((new_shared.player_id, new_shared.invitation, new_shared.game),
                         ("", lobby.ticket_id, "gomoku"))
        accesses_after_first = len(self.plugin.state.accesses)
        # Replaying the SAME action id returns the same URL and mints no extra ticket.
        status, replayed, _ = await self.client_action(c0, "invite_link", body=invited_body)
        self.assertEqual(status, 200, replayed)
        self.assertEqual(replayed.get("invite_url"), invite_url)
        self.assertEqual(len(self.plugin.state.accesses), accesses_after_first)

        # A brand-new browser opens the re-issued link: both seats are full, so
        # it becomes a read-only spectator and sees the table.
        s2, cookie2 = await self.relay_login(c2, new_token, "rename-invite-watch")
        self.assertEqual((cookie2["path"], cookie2["httponly"]), ("/", True))
        self.assertEqual((s2["room"]["my_seat"], s2["room"]["spectator"], s2["room"]["pvp"]),
                         (None, True, True))
        # The OLD shared ticket also still works and joins the same table.
        s3, _ = await self.relay_login(c3, token, "rename-old-ticket-watch")
        self.assertEqual((s3["room"]["spectator"], s3["room"]["my_seat"]), (True, None))

        # Lobby rename: trim/collapse whitespace, keep Chinese/emoji; only self.
        status, renamed0, _ = await self.client_action(c0, "rename_seat", "  阿青   队长  ")
        self.assertEqual(status, 200, renamed0)
        self.assertEqual(renamed0["room"]["seats"][0]["name"], "阿青 队长")
        self.assertEqual(renamed0["room"]["player"], "阿青 队长")
        self.assertEqual(renamed0["player"], "阿青 队长")
        status, renamed1, _ = await self.client_action(c1, "rename_seat", "小白🌸")
        self.assertEqual(status, 200, renamed1)
        self.assertEqual([item["name"] for item in renamed1["room"]["seats"]], ["阿青 队长", "小白🌸"])
        self.assertEqual(renamed1["room"]["seats"][1]["name"], "小白🌸")
        self.assertEqual((await self.client_state(c0))["room"]["seats"][1]["name"], "小白🌸")
        self.assertEqual((await self.client_state(c2))["room"]["seats"],
                         [{"seat": 0, "name": "阿青 队长"}, {"seat": 1, "name": "小白🌸"}])
        self.assertEqual((await self.client_state(c3))["room"]["seats"][0]["name"], "阿青 队长")

        # Invalid names are rejected with a friendly error and change nothing.
        for label, value in (("empty", ""), ("spaces", "   "), ("newline", "a\nb"),
                             ("too-long", "长" * 17)):
            before = (await self.client_state(c0))["room"]
            status, data, _ = await self.client_action(c0, "rename_seat", value)
            self.assertEqual(status, 400, (label, data))
            self.assertIn("昵称", data["error"])
            after = (await self.client_state(c0))["room"]
            self.assertEqual((after["seats"][0]["name"], after["revision"]),
                             (before["seats"][0]["name"], before["revision"]), label)
        before = (await self.client_state(c0))["room"]
        status, data, _ = await self.client_action(
            c0, "rename_seat", body={"id": uuid.uuid4().hex, "action": "rename_seat", "value": 123,
                                     "room_id": before["id"], "revision": before["revision"]})
        self.assertEqual(status, 400, data)
        self.assertEqual((await self.client_state(c0))["room"]["seats"][0]["name"], "阿青 队长")
        # Spectators cannot rename (or re-issue links) through the relay.
        status, data, _ = await self.client_action(c2, "rename_seat", "旁观改名")
        self.assertEqual(status, 403, data)
        status, data, _ = await self.client_action(c2, "invite_link")
        self.assertEqual(status, 403, data)

        # Starting uses the renamed seats in the new PvP match.
        status, started, _ = await self.client_action(c1, "start", "gomoku")
        self.assertEqual(status, 200, started)
        started_room = started["room"]
        self.assertEqual((started_room["phase"], started_room["pvp"]), ("playing", True))
        self.assertEqual([item["name"] for item in started_room["seats"]], ["阿青 队长", "小白🌸"])
        self.assertEqual(started_room["view"]["seat_names"], ["阿青 队长", "小白🌸"])
        self.assertEqual((await self.client_state(c2))["room"]["view"]["seat_names"], ["阿青 队长", "小白🌸"])
        # Rename is lobby-only: after start it is refused and keeps the name.
        status, data, _ = await self.client_action(c0, "rename_seat", "开局改名")
        self.assertEqual(status, 409, data)
        self.assertIn("开局后", data["error"])
        self.assertEqual((await self.client_state(c0))["room"]["seats"][0]["name"], "阿青 队长")
        # invite_link still works while playing and returns a cloud-base URL.
        status, playing_invite, _ = await self.client_action(c1, "invite_link")
        self.assertEqual(status, 200, playing_invite)
        self.assertTrue(str(playing_invite.get("invite_url", "")).startswith(self.url + "/#"))

    async def test_party_invite_link_opens_seat_and_rename_through_relay(self):
        """Real relay: party member re-issues cloud link -> new cookie takes a seat;
        rename works in the 4-seat lobby, old/new tickets keep working, 5th watches."""
        results = [item async for item in self.plugin.play_party(self.fixture.event("/play_party 猜数字"), "猜数字")]
        text = "\n".join(item.get_plain_text() if hasattr(item, "get_plain_text") else str(item)
                         for item in results)
        match = re.search(r"https?://[^\s\"'<>]+/#[A-Za-z0-9_\-]+", text)
        self.assertIsNotNone(match, text)
        token = urlsplit(match.group(0)).fragment
        lobby = self.plugin.state.rooms[self.fixture.origin]
        self.assertEqual((lobby.mode, lobby.game), ("party", "number"))
        clients = [aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
                   for _ in range(5)]
        for client in clients:
            self.addAsyncCleanup(client.close)
        c0, c1, c2, c3, c4 = clients
        s0, _ = await self.relay_login(c0, token, "party-v2-seat-zero")
        self.assertEqual((s0["room"]["party"], s0["room"]["my_seat"], len(s0["room"]["seats"])), (True, 0, 1))

        status, invited, _ = await self.client_action(c0, "invite_link")
        self.assertEqual(status, 200, invited)
        invite_url = invited.get("invite_url")
        self.assertTrue(str(invite_url).startswith(self.url + "/#"), invite_url)
        new_token = urlsplit(invite_url).fragment
        self.assertNotEqual(new_token, token)
        _, new_shared = self.plugin.web.access(new_token)
        self.assertEqual((new_shared.multi, new_shared.player_id, new_shared.invitation),
                         (True, "", lobby.ticket_id))

        # New ticket with a new browser takes a real party seat (2nd seat).
        s1, _ = await self.relay_login(c1, new_token, "party-v2-seat-one")
        self.assertEqual((s1["room"]["my_seat"], len(s1["room"]["seats"]), s1["can_start"]), (1, 2, True))
        # Old ticket still works and takes seat 2 (party allows up to four).
        s2, _ = await self.relay_login(c2, token, "party-v2-seat-two")
        self.assertEqual((s2["room"]["my_seat"], len(s2["room"]["seats"])), (2, 3))
        # Reusing the new ticket fills seat 3; the 5th browser is a spectator.
        s3, _ = await self.relay_login(c3, new_token, "party-v2-seat-three")
        self.assertEqual((s3["room"]["my_seat"], len(s3["room"]["seats"])), (3, 4))
        s4, _ = await self.relay_login(c4, new_token, "party-v2-watch-four")
        self.assertEqual((s4["room"]["spectator"], s4["room"]["my_seat"], s4["room"]["party"]),
                         (True, None, True))

        # Rename in the party lobby: each member only changes their own seat.
        status, r0, _ = await self.client_action(c0, "rename_seat", "队长 阿青")
        self.assertEqual(status, 200, r0)
        self.assertEqual(r0["room"]["seats"][0]["name"], "队长 阿青")
        status, r1, _ = await self.client_action(c1, "rename_seat", "小白")
        self.assertEqual(status, 200, r1)
        self.assertEqual([item["name"] for item in r1["room"]["seats"]],
                         ["队长 阿青", "小白", "玩家 3", "玩家 4"])
        self.assertEqual((await self.client_state(c2))["room"]["seats"][0]["name"], "队长 阿青")
        self.assertEqual((await self.client_state(c4))["room"]["seats"][1]["name"], "小白")
        for client, actor in ((c2, "玩家 3"), (c3, "玩家 4")):
            status, data, _ = await self.client_action(client, "rename_seat", f"{actor}·改名")
            self.assertEqual(status, 200, data)
        self.assertEqual([item["name"] for item in (await self.client_state(c0))["room"]["seats"]],
                         ["队长 阿青", "小白", "玩家 3·改名", "玩家 4·改名"])
        # Spectator cannot rename or issue links.
        status, data, _ = await self.client_action(c4, "rename_seat", "旁观者改名")
        self.assertEqual(status, 403, data)
        status, data, _ = await self.client_action(c4, "invite_link")
        self.assertEqual(status, 403, data)

        # Party start (by a non-first seat) keeps the four renamed seats.
        status, started, _ = await self.client_action(c3, "start", "")
        self.assertEqual(status, 200, started)
        room = started["room"]
        self.assertEqual((room["party"], room["mode"], room["phase"], room["game"]), (True, "party", "playing", "number"))
        self.assertFalse(room.get("pvp"))
        self.assertEqual([item["name"] for item in room["seats"]],
                         ["队长 阿青", "小白", "玩家 3·改名", "玩家 4·改名"])
        # Rename is refused once the party has started; spectator stays read-only.
        status, data, _ = await self.client_action(c0, "rename_seat", "迟到的改名")
        self.assertEqual(status, 409, data)
        self.assertEqual((await self.client_state(c0))["room"]["seats"][0]["name"], "队长 阿青")
        self.assertTrue((await self.client_state(c4))["room"]["spectator"])

    async def test_dots_boxes_first_edge_and_ai_reply_travel_through_relay(self):
        """Real relay: start dots_boxes -> draw a legal first edge -> AI answers."""
        started, _ = await self.action("start", "dots_boxes")
        room = started["room"]
        self.assertEqual((room["game"], room["script"]), ("dots_boxes", "games/dots-boxes.js"))
        view = room["view"]
        self.assertEqual((view["difficulty"], view["size"]), ("classic", 3))
        self.assertEqual((view["box_rows"], view["box_cols"], view["dot_rows"], view["dot_cols"]),
                         (3, 3, 4, 4))
        self.assertEqual((len(view["h"]), len(view["h"][0]), len(view["v"]), len(view["v"][0])),
                         (4, 3, 3, 4))
        self.assertTrue(all(cell == 0 for row in view["h"] + view["v"] for cell in row))
        self.assertEqual((view["move_count"], view["next"], view["scores"], view["boxes_claimed"]),
                         (0, "human", {"human": 0, "ai": 0}, 0))
        self.assertFalse(view["finished"])

        edge = {"row": 0, "col": 0, "dir": "h"}
        moved, _ = await self.action("move", json.dumps(edge))
        after = moved["room"]
        self.assertIsNotNone(after)
        first = after["view"]
        self.assertEqual((first["h"][0][0], first["h_edges"][0][0]), (1, 1))
        self.assertEqual((first["move_count"], first["next"], first["scores"], first["boxes_claimed"]),
                         (1, "ai", {"human": 0, "ai": 0}, 0))
        self.assertEqual((first["last_move"]["row"], first["last_move"]["col"],
                          first["last_move"]["dir"], first["last_move"]["seat"]), (0, 0, "h", 0))
        self.assertFalse(first["finished"])

        # The solo local AI answers after ai_delay; its first line cannot complete
        # a box on this near-empty board, so the turn comes back to the human.
        ai_seen = False
        for _ in range(160):
            state = await self.state()
            room_now = state.get("room")
            current = (room_now or {}).get("view") or {}
            if current.get("move_count", 0) >= 2:
                self.assertEqual(current["next"], "human")
                self.assertEqual(current["move_count"], 2)
                self.assertEqual(current["scores"], {"human": 0, "ai": 0})
                self.assertEqual((current["boxes_claimed"], current["finished"]), (0, False))
                self.assertEqual(sum(1 for row in current["h"] for cell in row if cell == 1), 1)
                self.assertEqual(sum(1 for row in current["h"] for cell in row if cell == 2)
                                 + sum(1 for row in current["v"] for cell in row if cell == 2), 1)
                self.assertEqual(current["last_move"]["seat"], 1)
                ai_seen = True
                break
            await asyncio.sleep(0.05)
        self.assertTrue(ai_seen, "dots_boxes AI reply did not arrive through the relay")
        self.assertTrue(all(task.done() for task in self.plugin.ai_tasks.values()))
        # The updated board is also readable through the relay after the AI turn.
        live = (await self.state())["room"]["view"]
        self.assertEqual((live["move_count"], live["next"], live["scores"]),
                         (2, "human", {"human": 0, "ai": 0}))

    async def test_create_table_pvp_from_library_through_relay(self):
        """Real relay: personal access create_table(pvp) -> invite_url joins seat 1 ->
        start -> move -> concede -> records -> again."""
        created, create_body = await self.action(
            "create_table", json.dumps({"mode": "pvp", "game": "gomoku"}))
        room = created["room"]
        self.assertEqual((room["mode"], room["phase"], room["game"], room["pvp"], room["my_seat"]),
                         ("pvp", "invite", "gomoku", True, 0))
        self.assertEqual(len(room["seats"]), 1)
        self.assertEqual(room["seats"][0]["name"], "玩家 1")
        invite_url = created.get("invite_url")
        self.assertTrue(str(invite_url).startswith(self.url + "/#"), invite_url)
        token = urlsplit(invite_url).fragment
        _ , shared = self.plugin.web.access(token)
        self.assertTrue(shared.multi)
        self.assertEqual((shared.player_id, shared.invitation), ("", room["ticket"]))
        created_id = room["id"]
        # Same action id replay is idempotent: same lobby / same link, no extra ticket.
        accesses = len(self.plugin.state.accesses)
        replayed, _ = await self.action("create_table", body=create_body)
        self.assertEqual((replayed["room"]["id"], replayed.get("invite_url")), (created_id, invite_url))
        self.assertEqual(len(replayed["room"]["seats"]), 1)
        self.assertEqual(len(self.plugin.state.accesses), accesses)

        # Creator alone cannot start a PvP table yet.
        status, data, _ = await self.client_action(self.client, "start", "gomoku")
        self.assertEqual(status, 409, data)
        self.assertIn("还差一位朋友", data["error"])
        self.assertEqual(self.plugin.state.rooms[self.fixture.origin].phase, "invite")

        # A new independent browser uses invite_url's token through the relay.
        c1 = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
        self.addAsyncCleanup(c1.close)
        s1, cookie1 = await self.relay_login(c1, token, "create-table-seat-one")
        self.assertEqual((cookie1["path"], s1["room"]["my_seat"], len(s1["room"]["seats"])),
                         ("/", 1, 2))
        self.assertTrue(s1["can_start"])
        # While the lobby is active, another seat cannot create a second table.
        status, data, _ = await self.client_action(
            c1, "create_table", json.dumps({"mode": "pvp", "game": "gomoku"}))
        self.assertEqual(status, 409, data)
        self.assertEqual(self.plugin.state.rooms[self.fixture.origin].uid, created_id)

        # Seat 1 starts; creator (seat 0) moves; seat 1 concedes (seat 0 wins).
        status, started, _ = await self.client_action(c1, "start", "gomoku")
        self.assertEqual(status, 200, started)
        started_room = started["room"]
        self.assertEqual((started_room["pvp"], started_room["phase"], len(started_room["seats"])),
                         (True, "playing", 2))
        self.assertNotEqual(started_room["id"], created_id)
        self.assertFalse(started_room["my_turn"])
        self.assertTrue((await self.client_state(self.client))["room"]["my_turn"])
        status, moved, _ = await self.client_action(self.client, "move", json.dumps({"x": 7, "y": 7}))
        self.assertEqual(status, 200, moved)
        self.assertEqual((moved["room"]["view"]["next"], moved["room"]["view"]["move_count"]), ("ai", 1))
        status, done, _ = await self.client_action(c1, "concede")
        self.assertEqual(status, 200, done)
        self.assertIsNone(done["room"])
        self.assertEqual((done["previous"]["outcome"], done["previous"]["my_seat"]), ("bot_won", 1))
        creator_state = await self.client_state(self.client)
        self.assertEqual((creator_state["previous"]["outcome"], creator_state["previous"]["my_seat"]),
                         ("user_won", 0))
        self.assertEqual(creator_state["game_records"]["gomoku"]["pvp_played"], 1)
        self.assertEqual(creator_state["game_records"]["gomoku"]["pvp_wins"], 1)
        self.assertEqual((done["game_records"]["gomoku"]["pvp_played"],
                          done["game_records"]["gomoku"]["pvp_losses"]), (1, 1))

        # Seat 1 can rematch through the relay; both seats and PvP survive.
        status, again, _ = await self.client_action(c1, "again", "gomoku")
        self.assertEqual(status, 200, again)
        new_room = again["room"]
        self.assertEqual((new_room["pvp"], new_room["phase"], new_room["game"], len(new_room["seats"])),
                         (True, "playing", "gomoku", 2))
        self.assertNotEqual(new_room["id"], started_room["id"])
        self.assertEqual((new_room["my_seat"], new_room["my_turn"]), (1, False))
        self.assertTrue((await self.client_state(self.client))["room"]["my_turn"])

    async def test_create_table_party_from_library_through_relay(self):
        """Real relay: personal access create_table(party 猜数字) -> invite_url fills
        two more seats -> start -> a real co-op guess updates the shared table."""
        created, create_body = await self.action(
            "create_table", json.dumps({"mode": "party", "game": "猜数字"}))
        room = created["room"]
        self.assertEqual((room["party"], room["mode"], room["phase"], room["game"], room["my_seat"]),
                         (True, "party", "invite", "number", 0))
        self.assertFalse(room.get("pvp"))
        self.assertEqual(len(room["seats"]), 1)
        invite_url = created.get("invite_url")
        self.assertTrue(str(invite_url).startswith(self.url + "/#"), invite_url)
        token = urlsplit(invite_url).fragment
        _, shared = self.plugin.web.access(token)
        self.assertEqual((shared.multi, shared.player_id, shared.invitation), (True, "", room["ticket"]))
        created_id = room["id"]
        replayed, _ = await self.action("create_table", body=create_body)
        self.assertEqual((replayed["room"]["id"], replayed.get("invite_url")), (created_id, invite_url))
        status, data, _ = await self.client_action(self.client, "start", "")
        self.assertEqual(status, 409, data)
        self.assertIn("还差一位朋友", data["error"])

        # Two new independent browsers open the same fresh ticket -> seats 1 and 2.
        c1 = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
        c2 = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), trust_env=False)
        for client in (c1, c2):
            self.addAsyncCleanup(client.close)
        s1, _ = await self.relay_login(c1, token, "create-party-seat-one")
        self.assertEqual((s1["room"]["my_seat"], len(s1["room"]["seats"]), s1["can_start"]), (1, 2, True))
        s2, _ = await self.relay_login(c2, token, "create-party-seat-two")
        self.assertEqual((s2["room"]["my_seat"], len(s2["room"]["seats"])), (2, 3))
        self.assertEqual([item["name"] for item in s2["room"]["seats"]],
                         ["玩家 1", "玩家 2", "玩家 3"])

        # Any member may start the party; a real guess by the creator updates the table.
        status, started, _ = await self.client_action(c2, "start", "")
        self.assertEqual(status, 200, started)
        started_room = started["room"]
        self.assertEqual((started_room["party"], started_room["mode"], started_room["phase"],
                          started_room["game"], len(started_room["seats"])),
                         (True, "party", "playing", "number", 3))
        self.assertFalse(started_room.get("pvp"))
        self.assertNotEqual(started_room["id"], created_id)
        initial = (await self.client_state(self.client))["room"]["view"]
        secret = self.plugin.state.rooms[self.fixture.origin].data["answer"]
        low, high = initial["range"]
        guess = high if low == secret else low
        status, guessed, _ = await self.client_action(self.client, "move", str(guess))
        self.assertEqual(status, 200, guessed)
        view = guessed["room"]["view"]
        expected_range = [low, guess - 1] if guess > secret else [guess + 1, high]
        self.assertEqual((view["range"], view["chances_left"], view["attempts"]),
                         (expected_range, initial["chances_left"] - 1, initial["attempts"]))
        self.assertNotIn("answer", view)
        other_view = (await self.client_state(c1))["room"]["view"]
        self.assertEqual((other_view["range"], other_view["chances_left"]),
                         (view["range"], view["chances_left"]))

    async def test_idiom_wordle_valid_guess_feedback_travels_through_relay(self):
        """Real relay: start idiom_wordle -> one legal guess with exact Wordle
        feedback -> invalid guess costs nothing; solo has no AI turn."""
        from astrbot_plugin_play_together.idiom_wordle import VOCABULARY, evaluate_guess

        started, _ = await self.action("start", "idiom_wordle")
        room = started["room"]
        self.assertEqual((room["game"], room["script"]), ("idiom_wordle", "games/idiom-wordle.js"))
        initial = room["view"]
        self.assertEqual((initial["length"], initial["max_attempts"], initial["attempts"],
                          initial["attempts_left"]), (4, 6, 0, 6))
        self.assertEqual((initial["guesses"], initial["status"], initial["finished"],
                          initial["outcome"], initial["next"]), ([], "playing", False, "", "human"))
        self.assertNotIn("answer", initial)
        self.assertEqual(self.plugin.ai_tasks, {})
        answer = self.plugin.state.rooms[self.fixture.origin].data["answer"]
        self.assertIn(answer, VOCABULARY)
        candidates = sorted(word for word in VOCABULARY if word != answer)
        # Prefer a non-answer guess sharing at least one character, so the marks
        # exercise real feedback (exact/present) without guessing the answer.
        guess = next((word for word in candidates if any(ch in answer for ch in word)), candidates[0])
        expected_marks = evaluate_guess(answer, guess)
        self.assertEqual(len(expected_marks), 4)
        self.assertTrue(set(expected_marks) <= {"exact", "present", "absent"})

        guessed, _ = await self.action("move", guess)
        view = guessed["room"]["view"]
        self.assertEqual((view["attempts"], view["attempts_left"]), (1, 5))
        self.assertEqual(len(view["guesses"]), 1)
        entry = view["guesses"][0]
        self.assertEqual((entry["attempt"], entry["guess"]), (1, guess))
        self.assertEqual(entry["marks"], expected_marks)
        self.assertEqual(entry["result"], expected_marks)
        self.assertEqual(len(entry["labels"]), 4)
        self.assertEqual([item["char"] for item in entry["characters"]], list(guess))
        self.assertEqual([item["state"] for item in entry["characters"]], expected_marks)
        self.assertEqual((view["status"], view["finished"], view["outcome"], view["next"]),
                         ("playing", False, "", "human"))
        self.assertNotIn("answer", view)
        self.assertTrue(all(task.done() for task in self.plugin.ai_tasks.values()))
        self.assertEqual(self.plugin.ai_tasks, {})
        self.assertEqual(view["last_event"]["type"], "guess")

        # An invalid (non-idiom) guess is rejected with a friendly reply and does
        # not consume an attempt or change the recorded feedback.
        rejected, _ = await self.action("move", "ABCD")
        rejected_view = rejected["room"]["view"]
        self.assertEqual((rejected_view["attempts"], rejected_view["attempts_left"]), (1, 5))
        self.assertEqual(len(rejected_view["guesses"]), 1)
        self.assertEqual(rejected_view["guesses"][0]["marks"], expected_marks)
        self.assertEqual((rejected_view["status"], rejected_view["finished"], rejected_view["next"]),
                         ("playing", False, "human"))
        self.assertNotIn("answer", rejected_view)
        self.assertTrue(rejected["room"].get("last_reply"))
        # The table stays AI-free and the same public feedback is readable again.
        self.assertEqual(self.plugin.ai_tasks, {})
        live = (await self.state())["room"]["view"]
        self.assertEqual((live["attempts"], live["guesses"][0]["marks"]), (1, expected_marks))
