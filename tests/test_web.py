"""Real HTTP requests against the optional service and the actual room worker."""

import asyncio
import copy
import importlib.util
import json
import sys
import time
import unittest
import uuid
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
AVAILABLE = all(importlib.util.find_spec(name) is not None for name in ("astrbot", "aiohttp"))
if AVAILABLE:
    import base64
    import aiohttp
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from astrbot.api.provider import ProviderRequest
    import test_plugin as fixtures
    from astrbot.api.star import Context
    from astrbot.core.provider.manager import ProviderManager
    from astrbot.core.provider.provider import STTProvider, TTSProvider
    from astrbot_plugin_play_together.game_api import Game, GameCategory, Turn
    from astrbot_plugin_play_together.games import GAMES, register_game
    from astrbot_plugin_play_together.interactive_story import CHAPTER_SYSTEM
    from astrbot_plugin_play_together.literary_room import LITERARY_PATH
    from astrbot_plugin_play_together.novel import NOVEL_PATH
    from astrbot_plugin_play_together.prompts import NOVEL_NARRATOR_SYSTEM
    from astrbot_plugin_play_together.state import Store, Room
    from astrbot_plugin_play_together.story_media import IDIOM_PICTURE_PATH, ILLUSTRATION_PATH
    from astrbot_plugin_play_together.web_voice import VOICE_PATH


@unittest.skipUnless(AVAILABLE, "Requires AstrBot SDK and aiohttp")
class WebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = fixtures.PluginTests()
        await self.fixture.asyncSetUp()
        self.plugin = self.fixture.plugin
        self.plugin.config.update(web_enabled=True, web_port=0, web_public_url="http://127.0.0.1:8765")
        await self.plugin.web.start()
        self.assertIsNotNone(self.plugin.web.site, self.plugin.web.error)
        port = self.plugin.web.site._server.sockets[0].getsockname()[1]
        self.base = f"http://127.0.0.1:{port}"
        self.plugin.web.base_url = self.base
        self.client = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        self.addAsyncCleanup(self.client.close)
        self.addAsyncCleanup(self.fixture.asyncTearDown)
        self.url = self.plugin.web.issue(self.fixture.origin, self.fixture.origin, "person", "朋友")
        await self.login(self.client, self.url)

    async def login(self, client, url):
        async with client.post(self.base + "/api/session", json={"token": urlsplit(url).fragment}) as response:
            self.assertEqual(response.status, 200, await response.text())
            self.assertTrue(response.cookies["play_room"]["httponly"])
            return await response.json()

    async def state(self, client=None):
        async with (client or self.client).get(self.base + "/api/state") as response:
            self.assertEqual(response.status, 200)
            return await response.json()

    async def action(self, action, value="", *, body=None, expected=200, client=None):
        if body is None:
            state = await self.state(client)
            room = state["room"] or state["previous"]
            body = {"action": action, "value": value, "id": uuid.uuid4().hex,
                    "room_id": room["id"] if room else None,
                    "revision": state["room"]["revision"] if state["room"] else None}
        async with (client or self.client).post(self.base + "/api/action", json=body) as response:
            data = await response.json()
            self.assertEqual(response.status, expected, data)
            return data, body

    async def test_workshop_routes_reviews_publishes_and_pins_open_games(self):
        from astrbot.api.provider import LLMResponse
        from astrbot.core.platform.message_session import MessageSession
        from astrbot.core.provider.provider import Provider
        from astrbot_plugin_play_together.studio import Workshop

        config = self.plugin.config
        config["workshop"] = {"enabled": True, "interval_hours": 0, "provider_id": "studio-model",
                              "designer_provider_id": "game-designer", "reviewer_provider_id": "game-reviewer"}
        store = self.plugin.workshop
        context = object.__new__(Context)
        context.__dict__.update(vars(self.plugin.context))
        self.plugin.context = context
        self.plugin.runtime.platform = lambda origin: (
            MessageSession.from_str(origin),
            SimpleNamespace(bot_self_id="bot", meta=lambda: self.fixture.event().platform_meta),
        )
        calls = []

        adventure = {
            "name": "灯塔寻路", "description": "带着一盏灯选择下一步。",
            "start": "dock", "stats": {"light": {"label": "灯光", "initial": 20, "max": 30}},
            "nodes": {
                "dock": {"title": "码头", "text": "你在雾里听见海浪。",
                         "choices": [{"label": "点灯上塔", "to": "tower", "requires": {"light": 1},
                                      "effects": {"light": -20}}, {"label": "在码头等等", "to": "dock"}]},
                "tower": {"title": "点亮雾海", "text": "塔灯亮了。", "ending": "win"},
            },
        }

        def request_tool(name, arguments):
            return LLMResponse(role="assistant", completion_text="", tools_call_name=[name],
                               tools_call_args=[arguments], tools_call_ids=[uuid.uuid4().hex])

        async def model(**kwargs):
            latest = kwargs["contexts"][-1]
            if latest.role != "user":
                return LLMResponse(role="assistant", completion_text="已完成本轮。")
            payload = json.loads(latest.content)
            names = [tool.name for tool in kwargs["func_tool"].tools]
            calls.append((names, payload))
            if names == ["delegate"]:
                key = "number" if "猜数字" in payload["goal"] else "studio_lighthouse"
                return request_tool("delegate", {"game_key": key, "brief": payload["goal"]})
            if names == ["submit_candidate"]:
                if payload["game"] == "number":
                    definition = {"settings": {"upper": 500}} if not payload["version"] else {"settings": {"attempts": 1}}
                else:
                    definition = copy.deepcopy(adventure)
                    if payload["feedback"]:
                        definition["nodes"]["dock"]["hint"] = "先看灯光余量。"
                    if payload["version"]:
                        definition["nodes"]["tower"]["text"] = "远方船只向你鸣笛。"
                return request_tool("submit_candidate", {"definition": json.dumps(definition), "change_note": "试玩版"})
            candidate = payload["candidate"]["definition"]
            needs_hint = payload["game"] == "studio_lighthouse" and not candidate["nodes"]["dock"].get("hint")
            return request_tool("review_candidate", {"verdict": "revise" if needs_hint else "approve",
                                                    "reasoning": "补上灯光提示" if needs_hint else "已推演两条路线"})

        provider = Mock(spec=Provider)
        provider.provider_config = {"id": "mock-provider", "max_context_tokens": 0}
        provider.get_model.return_value = "mock-model"
        provider.text_chat = AsyncMock(side_effect=model)
        context.provider_manager = SimpleNamespace(get_provider_by_id=AsyncMock(return_value=provider))
        context.tool_loop_agent = MethodType(Context.tool_loop_agent, context)
        event = self.fixture.event("做一款灯塔游戏")
        self.assertIn("管理员私聊", await self.plugin.model_workshop(event, "start", event.message_str))
        event.role = "admin"
        self.assertIn("已受理", await self.plugin.model_workshop(event, "start", event.message_str))
        key = "studio_lighthouse"

        async def until(predicate):
            async with asyncio.timeout(5):
                while not predicate():
                    await asyncio.sleep(0.02)

        store.start()
        await until(lambda: key in self.plugin.games() or any(job["state"] == "failed" for job in store.data["jobs"].values()))
        self.assertIn(key, self.plugin.games(), store.status(event.unified_msg_origin))
        catalog = (await self.state())["games"]
        self.assertEqual(next(item for item in catalog if item["key"] == key)["edition"], 1)
        opened, _ = await self.action("start", key)
        room = opened["room"]
        self.assertEqual(room["view"]["edition"], 1)
        self.assertNotIn("nodes", room["view"])
        self.assertEqual(room["controls"]["choices"][0]["label"], "点灯上塔")
        hinted, _ = await self.action("hint")
        self.assertEqual(hinted["room"]["view"]["hint"], "先看灯光余量。")

        store.submit(event.unified_msg_origin, "继续扩展灯塔结局")
        store.submit(event.unified_msg_origin, "把猜数字上限改成 500")
        store.submit(event.unified_msg_origin, "把猜数字改成只猜一次")
        await until(lambda: getattr(self.plugin.game_registry["number"], "edition", 0) == 2
                    and self.plugin.game_registry[key].edition == 2)
        finished, _ = await self.action("move", "0")
        self.assertEqual(finished["previous"]["view"]["text"], "塔灯亮了。")
        self.assertEqual(finished["previous"]["view"]["stats"][0]["value"], 0)
        replay, _ = await self.action("again")
        self.assertEqual(replay["room"]["view"]["edition"], 2)
        config["workshop"]["enabled"] = False
        self.assertEqual(store.rollback(key), f"{key} 已切换至 v1。")
        restored = Workshop(self.plugin, store.path.parent)
        self.assertEqual(restored.registry[key].edition, 1)
        self.assertEqual(self.plugin.options("number")["number_upper"], 500)
        self.assertEqual(self.plugin.options("number")["number_attempts"], 1)
        selected = {call.args[0] for call in context.provider_manager.get_provider_by_id.await_args_list}
        self.assertEqual(selected, {"studio-model", "game-designer", "game-reviewer"})
        game_prompts = [payload for names, payload in calls if names == ["submit_candidate"]]
        self.assertTrue(any(prompt["game"] == key and prompt["version"] == 1 and prompt["history"] for prompt in game_prompts))
        self.assertTrue(any(prompt["game"] == "number" and not prompt["history"] for prompt in game_prompts))
        async with self.client.get(self.base + "/assets/games/adventure.js") as response:
            self.assertEqual(response.status, 200)

    async def test_web_chat_moves_chat_and_replay_share_one_room(self):
        initial, start = await self.action("start", "number")
        room = self.plugin.state.rooms[self.fixture.origin]
        room.data["answer"] = 17
        uid = room.uid
        before = copy.deepcopy(room.data)
        chatted, _ = await self.action("chat", "你这局有信心吗？")
        self.assertEqual(self.plugin.state.rooms[self.fixture.origin].data, before)
        self.assertTrue(any(item["kind"] == "chat" for item in chatted["room"]["messages"]))
        await self.action("move", "12")
        state = await self.state()
        self.assertEqual(state["room"]["id"], uid)
        self.assertEqual(state["room"]["view"]["range"], [13, 30])
        self.assertEqual(state["room"]["view"]["chances_left"], 5)
        finished, body = await self.action("move", "17")
        self.assertIsNone(finished["room"])
        self.assertEqual(finished["previous"]["outcome"], "user_won")
        replay, _ = await self.action("again")
        self.assertNotEqual(replay["room"]["id"], uid)
        await self.action("move", body=body)  # retry the old winning HTTP request
        self.assertEqual((await self.state())["room"]["id"], replay["room"]["id"])
        self.assertEqual((await self.state())["room"]["view"]["chances_left"], 6)

    async def test_game_records_are_personal_persisted_and_never_leak(self):
        self.assertEqual((await self.state())["game_records"], {})
        catalog = (await self.state())["games"]
        self.assertTrue(all("game_records" not in item and "stats" not in item for item in catalog))
        # Starting, hinting and an unfinished guess must not count as played.
        await self.action("start", "number")
        await self.action("hint")
        self.plugin.state.rooms[self.fixture.origin].data["answer"] = 17
        await self.action("move", "12")
        self.assertEqual((await self.state())["game_records"], {})
        stopped, _ = await self.action("stop")
        self.assertEqual(stopped["previous"]["outcome"], "stopped")
        self.assertEqual((await self.state())["game_records"], {})
        await self.action("again")
        self.plugin.state.rooms[self.fixture.origin].data["answer"] = 17
        finished, win_body = await self.action("move", "17")
        self.assertEqual(finished["previous"]["outcome"], "user_won")
        expected = {"number": {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0,
                               "pvp_played": 0, "pvp_wins": 0, "pvp_losses": 0, "pvp_draws": 0,
                               "party_played": 0, "party_wins": 0, "party_losses": 0, "party_draws": 0,
                               "party_completed": 0}}
        self.assertEqual(finished["game_records"], expected)
        await self.action("move", body=win_body)  # an HTTP retry of the winning move
        self.assertEqual((await self.state())["game_records"], expected)
        # Persisting and reloading keeps the footprint.
        await self.plugin.persist()
        self.plugin.state = Store(self.fixture.folder.name).load()
        self.assertEqual((await self.state())["game_records"], expected)
        # Another player on the same origin cannot see or inherit these records.
        other = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        self.addAsyncCleanup(other.close)
        other_url = self.plugin.web.issue(self.fixture.origin, self.fixture.origin, "other", "另一位朋友")
        other_state = await self.login(other, other_url)
        self.assertEqual(other_state["game_records"], {})
        self.assertIsNone(other_state["previous"])
        # Nor does another conversation expose the same player's records.
        outsider = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        self.addAsyncCleanup(outsider.close)
        outsider_url = self.plugin.web.issue("test:FriendMessage:someone", "test:FriendMessage:someone", "person", "朋友")
        outsider_state = await self.login(outsider, outsider_url)
        self.assertEqual(outsider_state["game_records"], {})
        self.assertIsNone(outsider_state["previous"])

    async def test_twentyfour_http_accepts_safe_expression_and_records_win(self):
        import itertools
        from astrbot_plugin_play_together.twentyfour import ExpressionError, check_expression, solve_24

        state, _ = await self.action("start", "twentyfour")
        cards = state["room"]["view"]["cards"]
        self.assertEqual(len(cards), 4)
        self.assertEqual(state["room"]["view"]["attempts"], 0)
        self.assertEqual(state["room"]["script"], "games/twentyfour.js")

        wrong = None
        for ops in itertools.product("+-*/", repeat=3):
            candidate = f"{cards[0]}{ops[0]}{cards[1]}{ops[1]}{cards[2]}{ops[2]}{cards[3]}"
            try:
                checked = check_expression(candidate, cards)
            except ExpressionError:
                continue
            if checked.value != 24:
                wrong = candidate
                break
        self.assertIsNotNone(wrong)
        guessed, _ = await self.action("move", wrong)
        self.assertIsNotNone(guessed["room"])
        self.assertEqual(guessed["room"]["view"]["attempts"], 1)
        self.assertEqual(guessed["room"]["phase"], "playing")
        # An expression that is not built from these cards is rejected without
        # spending an attempt or ending the game.
        invalid, _ = await self.action("move", "not-an-expression")
        self.assertEqual(invalid["room"]["view"]["attempts"], 1)
        # Submitting the exact same illegal expression again gets the exact
        # same server reply (the renderer must still display it; its DOM
        # harness covers the repeated-identical-error regression).
        repeated, _ = await self.action("move", "not-an-expression")
        self.assertEqual(repeated["room"]["view"]["attempts"], 1)
        self.assertTrue(repeated["room"]["last_reply"])
        self.assertEqual(repeated["room"]["last_reply"], invalid["room"]["last_reply"])
        hinted, _ = await self.action("hint")
        self.assertIn("=", hinted["room"]["view"]["hint"])

        solutions = solve_24(cards, limit=1)
        self.assertTrue(solutions)
        finished, _ = await self.action("move", solutions[0])
        self.assertEqual(finished["previous"]["outcome"], "puzzle_win")
        self.assertTrue(finished["previous"]["view"]["expression"])
        self.assertEqual(finished["previous"]["view"]["attempts"], 1)
        self.assertEqual((await self.state())["game_records"]["twentyfour"]["wins"], 1)

    async def test_cross_game_bests_survive_switching_games_and_reload(self):
        from astrbot_plugin_play_together.twentyfour import solve_24

        # 24 点：零失误解出，最佳成绩应为 0 次试错。
        started, _ = await self.action("start", "twentyfour")
        self.assertIsNone(started["room"]["view"]["best_attempts"])
        solutions = solve_24(started["room"]["view"]["cards"], limit=1)
        self.assertTrue(solutions)
        solved, _ = await self.action("move", solutions[0])
        self.assertEqual(solved["previous"]["outcome"], "puzzle_win")
        self.assertEqual(solved["previous"]["view"]["best_attempts"], 0)
        target = self.plugin.state.targets[self.fixture.origin]
        player = target.last_player
        self.assertTrue(player)
        self.assertEqual(target.game_bests, {player: {"twentyfour": {"best_attempts": 0}}})

        # 最佳成绩是玩家存档的一部分，不只是内存里的 last_room。
        await self.plugin.persist()
        self.plugin.state = Store(self.fixture.folder.name).load()
        target = self.plugin.state.targets[self.fixture.origin]
        self.assertEqual(target.game_bests, {player: {"twentyfour": {"best_attempts": 0}}})
        self.assertEqual((await self.state())["game_records"]["twentyfour"]["wins"], 1)

        # 中间玩一局猜数字并答对：Target 的 last_game 变成 number。
        await self.action("start", "number")
        self.plugin.state.rooms[self.fixture.origin].data["answer"] = 17
        guessed, _ = await self.action("move", "17")
        self.assertEqual(guessed["previous"]["outcome"], "user_won")
        target = self.plugin.state.targets[self.fixture.origin]
        self.assertEqual(target.last_game, "number")
        self.assertEqual(target.game_bests[player]["twentyfour"], {"best_attempts": 0})

        # 再回 24 点：旧实现只在 last_game == key 时沿用 last_room，切游戏后
        # 最佳就丢了；现在应从 game_bests 恢复 best_attempts=0。
        reopened, _ = await self.action("start", "twentyfour")
        self.assertEqual(reopened["room"]["game"], "twentyfour")
        self.assertEqual(reopened["room"]["view"]["attempts"], 0)
        self.assertEqual(reopened["room"]["view"]["best_attempts"], 0)
        self.assertNotEqual(reopened["room"]["id"], started["room"]["id"])

        # 同游戏连续的“再来一局”仍沿用最佳成绩。
        stopped, _ = await self.action("concede")
        self.assertEqual(stopped["previous"]["outcome"], "stopped")
        again, _ = await self.action("again", "twentyfour")
        self.assertEqual(again["room"]["view"]["best_attempts"], 0)
        # The same-game last_room view is still merged on top, so the restart
        # avoids dealing the exact same hand again as before this change.
        self.assertNotEqual(again["room"]["view"]["cards"], stopped["previous"]["view"]["cards"])

    async def test_clear_records_only_clears_counts_and_keeps_best_scores(self):
        from astrbot_plugin_play_together.twentyfour import solve_24

        started, _ = await self.action("start", "twentyfour")
        solution = solve_24(started["room"]["view"]["cards"], limit=1)[0]
        solved, _ = await self.action("move", solution)
        self.assertEqual(solved["previous"]["outcome"], "puzzle_win")
        self.assertEqual(solved["game_records"]["twentyfour"]["wins"], 1)
        target = self.plugin.state.targets[self.fixture.origin]
        player = target.last_player
        bests = copy.deepcopy(target.game_bests)
        self.assertEqual(bests, {player: {"twentyfour": {"best_attempts": 0}}})

        # 清空战绩只移除个人计数；各玩法最佳成绩原样保留。
        cleared, _ = await self.action("clear_records")
        self.assertEqual(cleared["game_records"], {})
        self.assertEqual(self.plugin.state.targets[self.fixture.origin].game_bests, bests)
        self.assertEqual(self.plugin.state.targets[self.fixture.origin].game_bests[player]["twentyfour"],
                         {"best_attempts": 0})

        reopened, _ = await self.action("start", "twentyfour")
        self.assertEqual(reopened["room"]["view"]["best_attempts"], 0)

    async def test_legacy_save_without_game_bests_uses_the_last_room_fallback(self):
        from astrbot_plugin_play_together.twentyfour import solve_24

        started, _ = await self.action("start", "twentyfour")
        solution = solve_24(started["room"]["view"]["cards"], limit=1)[0]
        solved, _ = await self.action("move", solution)
        self.assertEqual(solved["previous"]["view"]["best_attempts"], 0)
        await self.plugin.persist()
        store = Store(self.fixture.folder.name)
        payload = json.loads(store.path.read_text(encoding="utf-8"))
        self.assertIn("game_bests", payload["targets"][self.fixture.origin])
        payload["targets"][self.fixture.origin].pop("game_bests")
        store.path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self.plugin.state = store.load()
        target = self.plugin.state.targets[self.fixture.origin]
        self.assertEqual(target.game_bests, {})
        self.assertEqual(target.last_game, "twentyfour")
        self.assertEqual(target.last_room["view"]["best_attempts"], 0)

        # 旧存档没有 game_bests，但 last_game 仍是 24 点：走 last_room 回退。
        restarted, _ = await self.action("again", "twentyfour")
        self.assertEqual(restarted["room"]["view"]["best_attempts"], 0)

    async def test_merge_2048_best_score_survives_switching_games(self):
        started, _ = await self.action("start", "merge_2048")
        self.assertEqual(started["room"]["view"]["best_score"], 0)
        room = self.plugin.state.rooms[self.fixture.origin]
        room.data["board"] = [[64, 64, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]]
        room.data.update(score=0, moves=0, best_score=0, over="")
        moved, _ = await self.action("move", "left")
        best = moved["room"]["view"]["best_score"]
        self.assertGreaterEqual(best, 128)
        self.assertEqual(moved["room"]["view"]["score"], best)
        conceded, _ = await self.action("concede")
        self.assertEqual(conceded["previous"]["outcome"], "stopped")
        self.assertEqual(conceded["previous"]["view"]["best_score"], best)
        target = self.plugin.state.targets[self.fixture.origin]
        player = target.last_player
        self.assertEqual(target.game_bests[player]["merge_2048"], {"best_score": best})

        await self.action("start", "number")
        self.plugin.state.rooms[self.fixture.origin].data["answer"] = 23
        guessed, _ = await self.action("move", "23")
        self.assertEqual(guessed["previous"]["outcome"], "user_won")
        self.assertEqual(self.plugin.state.targets[self.fixture.origin].last_game, "number")

        reopened, _ = await self.action("start", "merge_2048")
        self.assertEqual(reopened["room"]["game"], "merge_2048")
        self.assertEqual(reopened["room"]["view"]["score"], 0)
        self.assertEqual(reopened["room"]["view"]["best_score"], best)

    async def test_clear_records_only_removes_current_players_own_records(self):
        expected = {"number": {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0,
                               "pvp_played": 0, "pvp_wins": 0, "pvp_losses": 0, "pvp_draws": 0,
                               "party_played": 0, "party_wins": 0, "party_losses": 0, "party_draws": 0,
                               "party_completed": 0}}

        async def win_number(client, origin, answer=17):
            await self.action("start", "number", client=client)
            self.plugin.state.rooms[origin].data["answer"] = answer
            finished, _ = await self.action("move", str(answer), client=client)
            self.assertEqual(finished["previous"]["outcome"], "user_won")
            return finished

        await win_number(self.client, self.fixture.origin)
        self.assertEqual((await self.state())["game_records"], expected)
        # A second player on the same shared origin/Target builds their own record.
        other = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        self.addAsyncCleanup(other.close)
        other_url = self.plugin.web.issue(self.fixture.origin, self.fixture.origin, "other", "另一位朋友")
        self.assertEqual((await self.login(other, other_url))["game_records"], {})
        await win_number(other, self.fixture.origin, 23)
        self.assertEqual((await self.state(other))["game_records"], expected)
        # The same player id in another conversation has an independent footprint.
        elsewhere = "test:FriendMessage:elsewhere"
        outside = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        self.addAsyncCleanup(outside.close)
        elsewhere_url = self.plugin.web.issue(elsewhere, elsewhere, "person", "朋友")
        self.assertEqual((await self.login(outside, elsewhere_url))["game_records"], {})
        await win_number(outside, elsewhere)
        self.assertEqual((await self.state(outside))["game_records"], expected)

        before = await self.state()
        shared = self.plugin.state.targets[self.fixture.origin]
        before_room = copy.deepcopy(shared.last_room)
        before_recent = copy.deepcopy(shared.recent)
        before_chats = copy.deepcopy(shared.chats)
        before_room_id, before_last_player = shared.last_room_id, shared.last_player
        stranger = {"action": "clear_records", "value": "", "id": uuid.uuid4().hex, "room_id": None,
                    "revision": None, "player_id": "person"}
        async with aiohttp.ClientSession() as anonymous:
            async with anonymous.post(self.base + "/api/action", json=stranger) as response:
                self.assertEqual(response.status, 401)
        async with self.client.post(self.base + "/api/action", json={**stranger, "id": uuid.uuid4().hex},
                                    headers={"Origin": "https://foreign.example"}) as response:
            self.assertEqual(response.status, 403)
        self.assertEqual((await self.state())["game_records"], expected)

        # No room fields/revision are needed. Forged identity/session fields in
        # the body must never widen the target beyond the authenticated access.
        forged = {"action": "clear_records", "value": "", "id": uuid.uuid4().hex,
                  "room_id": None, "revision": None,
                  "player_id": "other", "origin": elsewhere, "scope": elsewhere,
                  "player": "other", "conversation": "forged"}
        cleared, body = await self.action("clear_records", body=forged)
        self.assertEqual(cleared["game_records"], {})
        self.assertEqual(cleared["messages"], before["messages"])
        # The shared Target keeps the finished-room projection, history and the
        # neighbour's entry: only this player's own counters were removed.
        self.assertEqual(shared.last_room, before_room)
        self.assertEqual(shared.last_room_id, before_room_id)
        self.assertEqual(shared.last_player, before_last_player)
        self.assertEqual(shared.recent, before_recent)
        self.assertEqual(shared.chats, before_chats)
        self.assertEqual(set(shared.game_records), {"other"})
        self.assertEqual(shared.game_records["other"], {"number": {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0}})
        self.assertEqual((await self.state())["game_records"], {})
        # The shared-origin neighbour and the same player elsewhere keep theirs.
        self.assertEqual((await self.state(other))["game_records"], expected)
        self.assertEqual((await self.state(outside))["game_records"], expected)
        # Repeating the clear, with a new id or the old receipt id, is a 200 empty result.
        repeated, _ = await self.action("clear_records", client=self.client)
        self.assertEqual(repeated["game_records"], {})
        replayed, _ = await self.action("clear_records", body=body)
        self.assertEqual(replayed["game_records"], {})
        # Persisted state keeps the other footprints while this one stays cleared.
        await self.plugin.persist()
        self.plugin.state = Store(self.fixture.folder.name).load()
        self.assertEqual((await self.state())["game_records"], {})
        self.assertEqual((await self.state(other))["game_records"], expected)
        self.assertEqual((await self.state(outside))["game_records"], expected)
        # A fresh game after clearing starts the personal count from one again.
        await win_number(self.client, self.fixture.origin, 11)
        self.assertEqual((await self.state())["game_records"], expected)
        # Clearing during an active room leaves the room itself untouched; the
        # next finished game is counted once more.
        started, _ = await self.action("start", "number")
        room_id = started["room"]["id"]
        active, _ = await self.action("clear_records", body={"action": "clear_records", "value": "", "id": uuid.uuid4().hex})
        self.assertEqual(active["room"]["id"], room_id)
        self.assertEqual(active["game_records"], {})
        self.plugin.state.rooms[self.fixture.origin].data["answer"] = 13
        finished, _ = await self.action("move", "13")
        self.assertEqual(finished["previous"]["outcome"], "user_won")
        self.assertEqual(finished["game_records"], expected)

    async def test_standalone_voice_uses_astrbot_models_for_the_inviting_session(self):
        room = await self.fixture.start("number", group="shared")
        event = self.fixture.event("/play_voice", user="another", group="shared")
        url = await self.plugin.room_link(event, standalone=True)
        self.assertEqual(urlsplit(url).query, "mode=voice")
        self.plugin.config.update(web_game_voice_enabled=False, web_asr_provider_id="legacy-asr",
                                  web_tts_provider_id="legacy-tts", web_dashscope_asr_model="legacy-direct")
        self.assertFalse((await self.state())["can_voice"])
        context = self.fixture.context
        profile = {"provider": [], "provider_settings": {},
                   "provider_stt_settings": {"enable": True, "provider_id": "recognizer"},
                   "provider_tts_settings": {"enable": True, "provider_id": "speaker"}}
        config_manager = SimpleNamespace(confs={"default": profile}, get_conf=Mock(return_value=profile))
        context.provider_manager = ProviderManager(config_manager, None, SimpleNamespace(default_persona=None))
        context.provider_manager.inst_map.update(recognizer=Mock(spec=STTProvider), speaker=Mock(spec=TTSProvider))
        context.get_using_stt_provider_async = MethodType(Context.get_using_stt_provider_async, context)
        context.get_using_tts_provider_async = MethodType(Context.get_using_tts_provider_async, context)
        self.enterContext(patch("astrbot.core.provider.manager.sp.get_async", new=AsyncMock(return_value=None)))
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
            async with client.post(self.base + "/api/session?mode=voice", json={"token": urlsplit(url).fragment}) as response:
                self.assertEqual(response.status, 200, await response.text())
                state = await response.json()
                self.assertTrue(state["can_voice"])
                self.assertIsNone(state["room"])
                self.assertFalse(state["messages"])
            async with client.get(self.base + VOICE_PATH + "?mode=voice") as response:
                self.assertEqual(response.status, 200, await response.text())
                available = await response.json()
                self.assertTrue(available["listen"] and available["speak"])
            self.assertEqual(config_manager.get_conf.call_count, 2)
            config_manager.get_conf.assert_called_with(event.unified_msg_origin)
            profile["provider_tts_settings"]["enable"] = False
            async with client.get(self.base + VOICE_PATH + "?mode=voice") as response:
                self.assertEqual(response.status, 200, await response.text())
                available = await response.json()
                self.assertTrue(available["listen"])
                self.assertFalse(available["speak"])
                self.assertIn("配置文件 → AI → 模型", available["speak_error"])
            async with client.get(self.base + VOICE_PATH) as response:
                self.assertEqual(response.status, 503)
            self.plugin.config["web_game_voice_enabled"] = True
            async with client.get(self.base + VOICE_PATH) as response:
                self.assertEqual(response.status, 403)
            body = {"action": "chat", "id": uuid.uuid4().hex, "value": "给我讲讲窗外的雨"}
            async with client.post(self.base + "/api/action?mode=voice", json=body) as response:
                self.assertEqual(response.status, 200, await response.text())
                state = await response.json()
                self.assertIsNone(state["room"])
                self.assertEqual(state["messages"][0]["text"], body["value"])
            self.assertEqual(self.plugin.runtime.generate.call_args.args[2]["game"], {"phase": "not_started"})
            self.assertEqual(self.plugin.state.rooms[room.scope].uid, room.uid)
            self.assertFalse(any(item.get("kind") == "chat" for item in room.messages))
            self.plugin.config["web_voice_enabled"] = False
            async with client.get(self.base + "/api/state?mode=voice") as response:
                self.assertFalse((await response.json())["can_voice"])

    async def test_novel_reads_only_the_saved_text_and_hands_off_listened_sections(self):
        event = self.fixture.event("/play_voice", group="novel-room")
        link = await self.plugin.room_link(event, standalone=True)
        await self.login(self.client, link)
        reply_path = Path(self.fixture.folder.name) / "novel.mp3"
        reply_path.write_bytes(b"voice")
        provider = SimpleNamespace(get_audio=AsyncMock(return_value=str(reply_path)))
        context = self.fixture.context
        context.get_using_tts_provider_async = AsyncMock(return_value=provider)
        api = self.base + NOVEL_PATH

        async def post(body, status=200):
            async with self.client.post(api, json=body) as response:
                self.assertEqual(response.status, status)
                return await response.json() if response.content_type == "application/json" else await response.read()

        body = {"id": "rain-book", "action": "paste", "title": "雨夜", "text": "雨敲着屋檐。\n\n钥匙其实在井底。"}
        book = (await post(body))["book"]
        self.assertEqual(book["sections"], ["雨敲着屋檐。", "钥匙其实在井底。"])
        await post({"action": "progress", "book": book["id"], "section": 1}, status=409)
        self.assertEqual(await post({"action": "audio", "book": book["id"], "section": 0,
                                     "text": "客户端提供的其他文本"}), b"voice")
        context.get_using_tts_provider_async.assert_awaited_once_with(umo=event.unified_msg_origin)
        provider.get_audio.assert_awaited_once_with("雨敲着屋檐。")
        progress = {"action": "progress", "book": book["id"], "section": 0}
        self.assertEqual(await post(progress), {"position": 1})
        self.assertEqual(await post(progress), {"position": 1})
        self.plugin.state = Store(Path(self.fixture.folder.name)).load()
        async with self.client.get(api) as response:
            self.assertEqual((await response.json())["book"]["position"], 1)
        request = ProviderRequest(prompt="刚才开头有什么声音？")
        await self.plugin.normal_request(self.fixture.event(request.prompt, group="novel-room"), request)
        context = [p.text for p in request.extra_user_content_parts if p.text.startswith("<play_together_novel_listening>")]
        self.assertEqual(len(context), 1)
        self.assertIn("雨敲着屋檐", context[0])
        self.assertNotIn("钥匙", context[0])
        other = ProviderRequest(prompt="小说叫什么？")
        await self.plugin.normal_request(self.fixture.event(other.prompt, user="different", group="novel-room"), other)
        self.assertFalse(any("novel_listening" in p.text for p in other.extra_user_content_parts))

    async def test_personal_narration_uses_current_chat_and_records_only_the_take_that_played(self):
        self.plugin.config.update(web_novel_provider_id="separate-writer",
                                  web_novel_narration_preferences="像讲给熟人，别每段都开玩笑")
        self.plugin.dialogue(self.fixture.origin, "person").append(
            {"id": "old-chat", "role": "human", "kind": "chat", "text": "紧张时慢点讲", "time": time.time()})
        narrator = self.plugin.runtime.generate
        narrator.side_effect = [
            json.dumps({"story": "你听，雨在屋檐上敲个不停。", "aside": "这种天气还一个人出门，胆子真大。"}),
            json.dumps({"story": "钥匙居然落在井底。", "aside": "我就知道。"}),
        ]
        self.plugin.web.voice.synthesize = AsyncMock(return_value=(b"voice", "audio/mpeg"))
        api = self.base + NOVEL_PATH

        async def post(body, expected=200):
            async with self.client.post(api, json=body) as response:
                self.assertEqual(response.status, expected)
                return await response.json() if response.content_type == "application/json" else await response.read()

        await post({"id": "book", "action": "paste", "title": "雨夜", "text": "雨敲着屋檐。\n\n钥匙在井底。"})
        first = {"book": "book", "action": "prepare", "section": 0, "style": "retell"}
        prepared, duplicate = await asyncio.gather(post(first), post(first))
        self.assertEqual(prepared, duplicate)
        narrator.assert_awaited_once()
        self.plugin.runtime.view.assert_awaited_once_with(self.fixture.origin, "person", "朋友", use_chat_provider=True)
        _, system, data = narrator.call_args.args
        self.assertEqual(system, NOVEL_NARRATOR_SYSTEM)
        self.assertEqual(data["style"], "retell")
        self.assertEqual(data["passage"], "雨敲着屋檐。")
        self.assertEqual(data["recent_chat"][-1]["text"], "紧张时慢点讲")
        self.assertIn("像讲给熟人", data["narration_preferences"])
        self.assertNotIn("钥匙", json.dumps(data, ensure_ascii=False))
        audio = {**first, "action": "audio", "take": prepared["take"]}
        await post({**audio, "take": "different"}, expected=409)
        await post(audio)
        self.plugin.web.voice.synthesize.assert_awaited_once_with(
            self.fixture.origin, prepared["story"] + "\n\n" + prepared["aside"])
        await post({**first, "section": 1})
        self.assertIn(prepared["aside"], str(narrator.call_args.args[2]["previous_narration"]))
        self.assertIsNone(self.plugin.web.novel.context(self.fixture.origin, "person"))
        await post({**audio, "action": "progress"})
        self.plugin.state = Store(self.fixture.folder.name).load()
        self.assertEqual((await post(first))["take"], prepared["take"])
        self.assertEqual(narrator.await_count, 2)
        context = self.plugin.web.novel.context(self.fixture.origin, "person")
        self.assertEqual(context["last_heard"], prepared["story"])
        self.assertEqual(context["narrator_asides"], [prepared["aside"]])
        self.assertNotIn("钥匙", str(context))
        async with self.client.get(api) as response:
            self.assertEqual((await response.json())["book"]["sections"], ["雨敲着屋檐。", "钥匙在井底。"])

    async def test_narration_falls_back_to_original_when_the_chat_model_response_is_invalid(self):
        self.plugin.runtime.generate.return_value = "invalid JSON"
        api = self.base + NOVEL_PATH
        async with self.client.post(api, json={"id": "raw", "action": "paste", "text": "潮水退下去了。"}) as response:
            self.assertEqual(response.status, 200)
        action = {"book": "raw", "section": 0, "action": "prepare", "style": "companion"}
        async with self.client.post(api, json=action) as response:
            self.assertEqual(response.status, 200)
            prepared = await response.json()
            self.assertEqual(prepared["style"], "original")
            self.assertEqual(prepared["story"], "潮水退下去了。")
            self.assertTrue(prepared["fallback"])
        self.plugin.config["web_novel_personal_narration"] = False
        async with self.client.post(api, json=action) as response:
            self.assertEqual((await response.json())["style"], "original")
        self.plugin.runtime.generate.assert_awaited_once()

    async def test_novel_custom_api_writes_and_continues_without_using_main_chat_model(self):
        requests = []

        async def completions(request):
            self.assertEqual(request.headers["Authorization"], "Bearer novel-key")
            payload = await request.json()
            self.assertEqual(payload["model"], "writer-model")
            data = json.loads(payload["messages"][1]["content"])
            requests.append(data)
            await asyncio.sleep(0.02)
            content = {"title": "潮声", "chapter_title": "拾音",
                       "text": "她坐在窗前。", "continuity": "女孩在海边等信。"}
            return web.json_response({"choices": [{"message": {"content": json.dumps(content)}}]})

        app = web.Application()
        app.router.add_post("/v1/chat/completions", completions)
        async with TestServer(app) as server:
            self.plugin.config.update(web_novel_api_base=str(server.make_url("/v1")), web_novel_model="writer-model",
                                      web_novel_api_key="novel-key", web_novel_provider_id="other-writer")
            self.fixture.context.llm_generate = AsyncMock()
            api = self.base + NOVEL_PATH

            async def post(body):
                async with self.client.post(api, json=body) as response:
                    self.assertEqual(response.status, 200, await response.text())
                    return await response.json()

            first = {"id": "first", "action": "write", "text": "海边女孩的故事"}
            await asyncio.gather(post(first), post(first))
            await post({"action": "progress", "book": "first", "section": 0})
            next_book = await post({"id": "next", "action": "continue", "book": "first"})
            self.assertEqual(next_book["book"]["chapter"], 2)
            self.assertEqual(len(requests), 2)
            self.assertEqual(requests[-1]["premise"], first["text"])
            self.assertEqual(requests[-1]["previous_ending"], "她坐在窗前。")
            self.assertEqual(requests[-1]["continuity"], "女孩在海边等信。")
            listening = self.plugin.web.novel.context(self.fixture.origin, "person")
            self.assertEqual(listening["chapter"], 1)
            self.assertEqual(listening["last_heard"], "她坐在窗前。")
            chapters = next_book["book"]["chapters"]
            self.assertEqual([chapter["id"] for chapter in chapters], ["first", "next"])
            self.plugin.state = Store(self.fixture.folder.name).load()
            async with self.client.get(api, params={"chapter": "first"}) as response:
                old = (await response.json())["book"]
                self.assertEqual(old["position"], 1)
                self.assertEqual(old["latest_id"], "next")
            await post({"action": "progress", "book": "next", "section": 0})
            await post({"action": "progress", "book": "first", "section": 0})
            async with self.client.get(api) as response:
                self.assertEqual((await response.json())["book"]["id"], "first")
            self.assertEqual(self.plugin.web.novel.context(self.fixture.origin, "person")["chapter"], 1)
            self.fixture.context.llm_generate.assert_not_awaited()

    async def test_novel_can_append_pasted_chapters_and_resume_the_most_recent_listening(self):
        api = self.base + NOVEL_PATH

        async def post(**body):
            async with self.client.post(api, json=body) as response:
                self.assertEqual(response.status, 200, await response.text())
                return await response.json()

        await post(action="paste", id="first", title="海风", text="灯亮了。\n\n钟响了。")
        await post(action="append", id="second", book="first", title="旧船", text="一艘船驶过。")
        await post(action="progress", book="first", section=0)
        self.plugin.state = Store(self.fixture.folder.name).load()
        async with self.client.get(api) as response:
            book = (await response.json())["book"]
            self.assertEqual(book["id"], "first")
            self.assertEqual(book["title"], "海风")
            self.assertEqual(book["position"], 1)
            self.assertEqual(book["latest_id"], "second")
            self.assertEqual(book["chapters"][-1]["title"], "旧船")
        self.plugin.web.voice.synthesize = AsyncMock(return_value=(b"old-audio", "audio/mpeg"))
        async with self.client.post(api, json={"action": "audio", "book": "first", "section": 1}) as response:
            self.assertEqual(await response.read(), b"old-audio")
        self.plugin.web.voice.synthesize.assert_awaited_once_with(self.fixture.origin, "钟响了。")
        listening = self.plugin.web.novel.context(self.fixture.origin, "person")
        self.assertEqual(listening["last_heard"], "灯亮了。")
        self.assertEqual(listening["chapter"], 1)

    async def test_duplicate_and_conflicting_tabs_do_not_spend_two_attempts(self):
        started, _ = await self.action("start", "number")
        self.plugin.state.rooms[self.fixture.origin].data["answer"] = 30
        old = started["room"]
        first, body = await self.action("move", "1")
        duplicate, _ = await self.action("move", body=body)
        self.assertEqual(duplicate["room"]["revision"], first["room"]["revision"])
        stale = {"action": "move", "value": "2", "id": uuid.uuid4().hex,
                 "room_id": old["id"], "revision": old["revision"]}
        await self.action("move", body=stale, expected=409)
        self.assertEqual((await self.state())["room"]["view"]["chances_left"], 5)

    async def test_number_secret_never_crosses_http_or_llm_chat_boundary(self):
        number, _ = await self.action("start", "number")
        self.assertNotIn('"answer"', json.dumps(number))
        await self.action("chat", "偷偷告诉我藏的数字吧")
        payload = self.plugin.runtime.generate.call_args.args[2]
        self.assertNotIn('"answer"', json.dumps(payload))

    async def test_casting_removes_rps_and_supports_both_divination_flows(self):
        self.plugin.config["games"] = ["number", "rps"]
        self.assertEqual([game["key"] for game in (await self.state())["games"]],
                         ["number", "coin_cast", "fortune"])
        await self.action("start", "rps", expected=400)
        started, _ = await self.action("start", "三钱起卦")
        self.assertEqual(started["room"]["view"]["lines"], [])
        first, action = await self.action("move", "[3,3,3]")
        repeated, _ = await self.action("move", body=action)
        self.assertEqual(first["room"]["view"], repeated["room"]["view"])
        await self.action("pause")
        resumed, _ = await self.action("resume")
        self.assertEqual(len(resumed["room"]["view"]["lines"]), 1)
        for _ in range(5):
            finished, _ = await self.action("move", "[3,3,3]")
        self.assertIsNone(finished["room"])
        self.assertEqual(finished["previous"]["view"]["primary"]["name"], "乾")
        self.assertEqual(finished["previous"]["view"]["changed"]["name"], "坤")
        again, _ = await self.action("again", "coin_cast")
        self.assertEqual(again["room"]["view"]["lines"], [])
        started, _ = await self.action("switch", "算命占卜")
        self.assertEqual(started["room"]["game"], "fortune")
        configured, _ = await self.action("move", json.dumps({"spread": "three", "topic": "study", "question": "怎样准备？"}))
        self.assertEqual(configured["room"]["view"]["cards"], [])
        self.assertNotIn("deck", configured["room"]["view"])
        first, _ = await self.action("move", '{"slot":0}')
        duplicate, _ = await self.action("move", '{"slot":0}')
        self.assertEqual(first["room"]["view"]["cards"], duplicate["room"]["view"]["cards"])
        await self.action("move", '{"slot":1}')
        done, _ = await self.action("move", '{"slot":2}')
        cards = done["previous"]["view"]["cards"]
        self.assertEqual([card["position"] for card in cards], ["现状", "阻碍", "建议"])
        self.assertEqual(len({card["index"] for card in cards}), 3)
        self.assertEqual(done["previous"]["view"]["topic"], "学业与成长")
        self.assertEqual(done["previous"]["view"]["question"], "怎样准备？")

    async def test_story_opening_and_continuation_use_the_real_model_hook(self):
        self.plugin.config["story_rounds"] = 2
        state, _ = await self.action("start", "story")
        self.assertIn("小鸭子", state["room"]["view"]["story"][0])
        state, _ = await self.action("move", "猫问它是不是来送快递。")
        self.assertEqual(len(state["room"]["view"]["story"]), 3)
        self.assertEqual(state["room"]["view"]["story"][1], "猫问它是不是来送快递。")
        finished, _ = await self.action("move", "鸭子终于找到了自己的家。")
        self.assertIsNone(finished["room"])
        self.assertEqual(finished["previous"]["outcome"], "story_finished")
        self.assertEqual(len(finished["previous"]["view"]["story"]), 5)
        self.assertFalse(self.fixture.messages)  # web actions don't spam the platform

    async def test_roleplay_choices_only_persists_chapters_and_uses_dedicated_provider(self):
        self.plugin.config["writing"] = {"provider_id": "writer", "chapter_chars": 900, "style": "悬疑"}
        ordinary_view = SimpleNamespace(provider_id="ordinary")
        self.plugin.runtime.view.return_value = ordinary_view
        self.plugin.runtime.generate.return_value = json.dumps({
            "title": "雨夜", "text": "你收到一封无署名的信。", "continuity": "信里有暗号。",
            "choices": ["拆信", "找店员", "去门外看看"],
        })
        before, _ = await self.action("start", "角色扮演")
        self.assertEqual(before["room"]["view"]["chapters"], [])
        first, _ = await self.action("move", json.dumps({"start": True, "role": "图书管理员"}))
        self.assertEqual(first["room"]["view"]["role"], "图书管理员")
        view, system, prompt = self.plugin.runtime.generate.call_args.args
        self.assertEqual((view.provider_id, system, ordinary_view.provider_id), ("writer", CHAPTER_SYSTEM, "ordinary"))
        self.assertEqual((prompt["chapter_chars"], prompt["story_style"]), (900, "悬疑"))
        rejected, _ = await self.action("move", '{"text":"自由行动"}')
        self.assertEqual(len(rejected["room"]["view"]["chapters"]), 1)
        second, action = await self.action("move", '{"choice":1}')
        self.assertEqual(len(second["room"]["view"]["chapters"]), 2)
        payload = self.plugin.runtime.generate.call_args.args[2]
        self.assertEqual(payload["action"], "找店员")
        self.assertEqual(payload["continuity"], "信里有暗号。")
        retried, _ = await self.action("move", body=action)
        self.assertEqual(len(retried["room"]["view"]["chapters"]), 2)
        await self.action("pause")
        resumed, _ = await self.action("resume")
        self.assertEqual(resumed["room"]["view"]["chapters"], second["room"]["view"]["chapters"])
        finished, _ = await self.action("concede")
        self.assertEqual(len(finished["previous"]["view"]["chapters"]), 3)
        self.assertEqual(finished["previous"]["view"]["choices"], [])

    async def test_story_illustration_config_connects_to_provider_and_requires_chapter_access(self):
        calls = []
        png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+l5X8AAAAASUVORK5CYII="

        async def generate(request):
            calls.append((request.headers.get("Authorization"), await request.json()))
            return web.json_response({"data": [{"b64_json": png}]})

        app = web.Application()
        app.router.add_post("/v1/images/generations", generate)
        async with TestServer(app) as provider:
            self.plugin.config["painting"] = {"backend": "OpenAI 兼容", "base_url": str(provider.make_url("/v1")),
                                              "model": "test-image", "api_key": "test-key", "shape": "横幅"}
            await self.action("start", "serial_story")
            current, _ = await self.action("move", '{"start":true,"input":"mixed"}')
            self.assertTrue(current["room"]["view"]["can_illustrate"])
            room_id = current["room"]["id"]
            endpoint = self.base + ILLUSTRATION_PATH
            async with self.client.post(endpoint, json={"room": room_id, "chapter": 5}) as response:
                self.assertEqual(response.status, 404)
            async with self.client.post(endpoint, json={"room": room_id, "chapter": 0}) as response:
                self.assertEqual(response.status, 200, await response.text())
                self.assertEqual((await response.json())["image"], f"data:image/png;base64,{png}")
            async with self.client.get(endpoint, params={"room": room_id, "chapter": 0}) as response:
                self.assertEqual(response.status, 200)
                image = (await response.json())["image"]
                self.assertTrue(base64.b64decode(image.split(",", 1)[1]).startswith(b"\x89PNG"))
            other_link = self.plugin.web.issue(self.fixture.origin, self.fixture.origin, "other", "其他玩家")
            async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as other:
                await self.login(other, other_link)
                async with other.get(endpoint, params={"room": room_id, "chapter": 0}) as response:
                    self.assertEqual(response.status, 404)
        self.assertEqual(len(calls), 1)
        auth, body = calls[0]
        self.assertEqual((auth, body["model"], body["size"]), ("Bearer test-key", "test-image", "1536x1024"))

    async def test_picture_puzzle_generates_once_and_keeps_answer_private(self):
        calls = []
        png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+l5X8AAAAASUVORK5CYII="

        async def generate(request):
            calls.append(await request.json())
            return web.json_response({"data": [{"b64_json": png}]})

        app = web.Application()
        app.router.add_post("/v1/images/generations", generate)
        async with TestServer(app) as provider:
            self.plugin.config["painting"] = {"backend": "OpenAI 兼容", "base_url": str(provider.make_url("/v1")),
                                              "model": "test-image"}
            state, _ = await self.action("start", "看图猜成语")
            room = self.plugin.state.rooms[self.fixture.origin]
            answer = room.data["answer"]
            room_id = state["room"]["id"]
            self.assertNotIn(answer, json.dumps(state, ensure_ascii=False))
            self.assertTrue(state["room"]["view"]["can_illustrate"])
            self.assertFalse(state["room"]["view"]["picture_ready"])
            self.assertNotIn("symbols", state["room"]["view"])
            await self.action("move", answer, expected=409)
            endpoint = self.base + IDIOM_PICTURE_PATH
            for _ in range(2):
                async with self.client.post(endpoint, json={"room": room_id}) as response:
                    self.assertEqual(response.status, 200, await response.text())
                    self.assertEqual((await response.json())["image"], f"data:image/png;base64,{png}")
            self.plugin.web.story_media.cache.clear()
            self.assertTrue((await self.state())["room"]["view"]["picture_ready"])
            other_link = self.plugin.web.issue(self.fixture.origin, self.fixture.origin, "other", "其他玩家")
            async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as other:
                await self.login(other, other_link)
                async with other.get(endpoint, params={"room": room_id}) as response:
                    self.assertEqual(response.status, 404)
            done, _ = await self.action("move", answer)
            self.assertEqual(done["previous"]["view"]["answer"], answer)
            async with self.client.get(endpoint, params={"room": room_id}) as response:
                self.assertTrue((await response.json())["image"])
            await self.action("again", "idiom_picture")
            self.assertNotEqual(self.plugin.state.rooms[self.fixture.origin].data["answer"], answer)
        self.assertEqual(len(calls), 1)
        self.assertNotIn(answer, calls[0]["prompt"])
        self.assertIn("不要出现文字", calls[0]["prompt"])

    async def test_picture_puzzle_without_image_backend_keeps_hint_and_reveal_available(self):
        state, _ = await self.action("start", "idiom_picture")
        view = state["room"]["view"]
        self.assertFalse(view["can_illustrate"])
        self.assertFalse(view["picture_ready"])

        hinted, _ = await self.action("hint")
        self.assertIn("hint", hinted["room"]["view"])
        self.assertEqual(hinted["room"]["view"]["chances_left"], 5)

        finished, _ = await self.action("concede")
        self.assertEqual(finished["previous"]["outcome"], "bot_won")
        self.assertTrue(finished["previous"]["view"]["answer"])
        restarted, _ = await self.action("again", "idiom_picture")
        self.assertFalse(restarted["room"]["view"]["can_illustrate"])

    async def test_default_game_settings_migrate_without_changing_custom_selection(self):
        words = {"idiom_picture", "idiom_chain"}
        self.plugin.config["games"] = [name for name in GAMES if name not in words]
        await self.plugin.migrate_game_settings()
        self.assertEqual(set(self.plugin.config["games"]), set(GAMES))
        self.plugin.config["games"] = ["story", "number"]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], ["story", "number"])

    async def test_previous_defaults_gain_puzzle_games_without_touching_custom_selection(self):
        self.plugin.state.story_config_migrated = True
        self.plugin.state.word_games_config_migrated = True
        self.plugin.state.puzzle_games_config_migrated = False
        previous_default = ["number", "idiom_chain", "idiom_picture", "story", "serial_story",
                            "roleplay", "gomoku", "xiangqi", "coin_cast", "fortune"]
        self.plugin.config["games"] = list(previous_default)
        await self.plugin.migrate_game_settings()
        migrated = self.plugin.config["games"]
        self.assertEqual(migrated.index("merge_2048"), migrated.index("roleplay") + 1)
        self.assertEqual(migrated.index("memory_match"), migrated.index("merge_2048") + 1)
        self.assertEqual(set(self.plugin.config["games"]), set(GAMES))
        self.assertTrue(self.plugin.state.puzzle_games_config_migrated)

        self.plugin.state.puzzle_games_config_migrated = False
        self.plugin.config["games"] = ["number", "gomoku"]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], ["number", "gomoku"])
        self.assertTrue(self.plugin.state.puzzle_games_config_migrated)

    async def test_word_era_default_gets_words_and_puzzle_games_in_order(self):
        self.plugin.state.story_config_migrated = True
        self.plugin.state.word_games_config_migrated = False
        self.plugin.state.puzzle_games_config_migrated = False
        self.plugin.config["games"] = ["number", "story", "serial_story", "roleplay",
                                       "gomoku", "xiangqi", "coin_cast", "fortune"]
        await self.plugin.migrate_game_settings()
        self.assertEqual(set(self.plugin.config["games"]), set(GAMES))
        for key in ("idiom_chain", "idiom_picture", "merge_2048", "memory_match"):
            self.assertIn(key, self.plugin.config["games"])

    async def test_previous_defaults_gain_expansion_games_in_their_shelves(self):
        self.plugin.state.story_config_migrated = True
        self.plugin.state.word_games_config_migrated = True
        self.plugin.state.puzzle_games_config_migrated = True
        self.plugin.state.expansion_games_config_migrated = False
        self.plugin.state.sokoban_games_config_migrated = False
        self.plugin.state.reversi_games_config_migrated = False
        self.plugin.state.slide_games_config_migrated = False
        previous_default = [key for key in GAMES if key not in (
            "minesweeper", "connect_four", "sokoban", "reversi", "slide_puzzle")]
        self.plugin.config["games"] = list(previous_default)
        await self.plugin.migrate_game_settings()
        migrated = self.plugin.config["games"]
        self.assertEqual(migrated.index("minesweeper"), migrated.index("memory_match") + 1)
        self.assertEqual(migrated.index("connect_four"), migrated.index("xiangqi") + 1)
        self.assertEqual(set(migrated), set(GAMES))
        self.assertTrue(self.plugin.state.expansion_games_config_migrated)

        self.plugin.state.expansion_games_config_migrated = False
        self.plugin.config["games"] = ["number", "gomoku"]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], ["number", "gomoku"])
        self.assertTrue(self.plugin.state.expansion_games_config_migrated)

    async def test_previous_defaults_gain_sokoban_without_touching_custom_selection(self):
        self.plugin.state.story_config_migrated = True
        self.plugin.state.word_games_config_migrated = True
        self.plugin.state.puzzle_games_config_migrated = True
        self.plugin.state.expansion_games_config_migrated = True
        self.plugin.state.sokoban_games_config_migrated = False
        self.plugin.state.reversi_games_config_migrated = False
        self.plugin.state.slide_games_config_migrated = False
        previous_default = [key for key in GAMES if key not in ("sokoban", "reversi", "slide_puzzle")]
        self.plugin.config["games"] = list(previous_default)
        await self.plugin.migrate_game_settings()
        migrated = self.plugin.config["games"]
        self.assertEqual(migrated.index("sokoban"), migrated.index("minesweeper") + 1)
        self.assertEqual(set(migrated), set(GAMES))
        self.assertTrue(self.plugin.state.sokoban_games_config_migrated)

        self.plugin.state.sokoban_games_config_migrated = False
        self.plugin.config["games"] = ["number", "gomoku"]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], ["number", "gomoku"])
        self.assertTrue(self.plugin.state.sokoban_games_config_migrated)

    async def test_previous_defaults_gain_reversi_without_touching_custom_selection(self):
        self.plugin.state.story_config_migrated = True
        self.plugin.state.word_games_config_migrated = True
        self.plugin.state.puzzle_games_config_migrated = True
        self.plugin.state.expansion_games_config_migrated = True
        self.plugin.state.sokoban_games_config_migrated = True
        self.plugin.state.reversi_games_config_migrated = False
        self.plugin.state.slide_games_config_migrated = False
        previous_default = [key for key in GAMES if key not in ("reversi", "slide_puzzle")]
        self.plugin.config["games"] = list(previous_default)
        await self.plugin.migrate_game_settings()
        migrated = self.plugin.config["games"]
        self.assertEqual(migrated.index("reversi"), migrated.index("connect_four") + 1)
        self.assertEqual(set(migrated), set(GAMES))
        self.assertTrue(self.plugin.state.reversi_games_config_migrated)

        self.plugin.state.reversi_games_config_migrated = False
        self.plugin.config["games"] = ["number", "gomoku"]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], ["number", "gomoku"])
        self.assertTrue(self.plugin.state.reversi_games_config_migrated)

    async def test_previous_defaults_gain_slide_puzzle_without_touching_custom_selection(self):
        self.plugin.state.story_config_migrated = True
        self.plugin.state.word_games_config_migrated = True
        self.plugin.state.puzzle_games_config_migrated = True
        self.plugin.state.expansion_games_config_migrated = True
        self.plugin.state.sokoban_games_config_migrated = True
        self.plugin.state.reversi_games_config_migrated = True
        self.plugin.state.slide_games_config_migrated = False
        previous_default = [key for key in GAMES if key != "slide_puzzle"]
        self.plugin.config["games"] = list(previous_default)
        await self.plugin.migrate_game_settings()
        migrated = self.plugin.config["games"]
        self.assertEqual(migrated.index("slide_puzzle"), migrated.index("sokoban") + 1)
        self.assertEqual(set(migrated), set(GAMES))
        self.assertTrue(self.plugin.state.slide_games_config_migrated)

        self.plugin.state.slide_games_config_migrated = False
        self.plugin.config["games"] = ["number", "gomoku"]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], ["number", "gomoku"])
        self.assertTrue(self.plugin.state.slide_games_config_migrated)

    async def test_previous_defaults_gain_twentyfour_without_touching_custom_selection(self):
        self.plugin.state.story_config_migrated = True
        self.plugin.state.word_games_config_migrated = True
        self.plugin.state.puzzle_games_config_migrated = True
        self.plugin.state.expansion_games_config_migrated = True
        self.plugin.state.sokoban_games_config_migrated = True
        self.plugin.state.reversi_games_config_migrated = True
        self.plugin.state.slide_games_config_migrated = True
        self.plugin.state.twentyfour_games_config_migrated = False
        previous_default = [key for key in GAMES if key != "twentyfour"]
        self.plugin.config["games"] = list(previous_default)
        await self.plugin.migrate_game_settings()
        migrated = self.plugin.config["games"]
        self.assertEqual(migrated.index("twentyfour"), migrated.index("slide_puzzle") + 1)
        self.assertEqual(set(migrated), set(GAMES))
        self.assertTrue(self.plugin.state.twentyfour_games_config_migrated)

        self.plugin.state.twentyfour_games_config_migrated = False
        self.plugin.config["games"] = ["number", "gomoku"]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], ["number", "gomoku"])
        self.assertTrue(self.plugin.state.twentyfour_games_config_migrated)

    async def test_previous_defaults_gain_sudoku_and_link_match_without_touching_custom_selection(self):
        for flag in ("story_config_migrated", "word_games_config_migrated", "puzzle_games_config_migrated",
                     "expansion_games_config_migrated", "sokoban_games_config_migrated",
                     "reversi_games_config_migrated", "slide_games_config_migrated",
                     "twentyfour_games_config_migrated"):
            setattr(self.plugin.state, flag, True)
        self.plugin.state.sudoku_games_config_migrated = False
        self.plugin.state.link_games_config_migrated = False
        previous_default = [key for key in GAMES if key not in ("sudoku", "link_match")]
        self.plugin.config["games"] = list(previous_default)
        await self.plugin.migrate_game_settings()
        migrated = self.plugin.config["games"]
        self.assertEqual(migrated.index("sudoku"), migrated.index("twentyfour") + 1)
        self.assertEqual(migrated.index("link_match"), migrated.index("sudoku") + 1)
        self.assertEqual(set(migrated), set(GAMES))
        self.assertTrue(self.plugin.state.sudoku_games_config_migrated)
        self.assertTrue(self.plugin.state.link_games_config_migrated)

    async def test_previous_defaults_gain_jungle_chess_without_touching_custom_selection(self):
        for flag in ("story_config_migrated", "word_games_config_migrated", "puzzle_games_config_migrated",
                     "expansion_games_config_migrated", "sokoban_games_config_migrated",
                     "reversi_games_config_migrated", "slide_games_config_migrated",
                     "twentyfour_games_config_migrated", "sudoku_games_config_migrated",
                     "link_games_config_migrated"):
            setattr(self.plugin.state, flag, True)
        self.plugin.state.jungle_games_config_migrated = False
        self.plugin.config["games"] = [key for key in GAMES if key != "jungle_chess"]
        await self.plugin.migrate_game_settings()
        migrated = self.plugin.config["games"]
        self.assertEqual(migrated.index("jungle_chess"), migrated.index("link_match") + 1)
        self.assertEqual(set(migrated), set(GAMES))
        self.assertTrue(self.plugin.state.jungle_games_config_migrated)

    async def test_previous_defaults_gain_blackjack_and_hanoi_without_touching_custom_selection(self):
        for flag in ("story_config_migrated", "word_games_config_migrated", "puzzle_games_config_migrated",
                     "expansion_games_config_migrated", "sokoban_games_config_migrated",
                     "reversi_games_config_migrated", "slide_games_config_migrated",
                     "twentyfour_games_config_migrated", "sudoku_games_config_migrated",
                     "link_games_config_migrated", "jungle_games_config_migrated"):
            setattr(self.plugin.state, flag, True)
        self.plugin.state.blackjack_games_config_migrated = False
        self.plugin.state.hanoi_games_config_migrated = False
        self.plugin.config["games"] = [key for key in GAMES if key not in ("blackjack", "hanoi")]
        await self.plugin.migrate_game_settings()
        migrated = self.plugin.config["games"]
        self.assertEqual(migrated.index("blackjack"), migrated.index("number") + 1)
        self.assertEqual(migrated.index("hanoi"), migrated.index("link_match") + 1)
        self.assertEqual(set(migrated), set(GAMES))
        self.assertTrue(self.plugin.state.blackjack_games_config_migrated)
        self.assertTrue(self.plugin.state.hanoi_games_config_migrated)

        self.plugin.state.blackjack_games_config_migrated = False
        self.plugin.state.hanoi_games_config_migrated = False
        self.plugin.config["games"] = ["number", "gomoku"]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], ["number", "gomoku"])
        self.assertTrue(self.plugin.state.blackjack_games_config_migrated)
        self.assertTrue(self.plugin.state.hanoi_games_config_migrated)

        self.plugin.state.jungle_games_config_migrated = False
        self.plugin.config["games"] = ["number", "gomoku"]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], ["number", "gomoku"])
        self.assertTrue(self.plugin.state.jungle_games_config_migrated)

        self.plugin.state.sudoku_games_config_migrated = False
        self.plugin.state.link_games_config_migrated = False
        self.plugin.config["games"] = ["number", "gomoku"]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], ["number", "gomoku"])
        self.assertTrue(self.plugin.state.sudoku_games_config_migrated)
        self.assertTrue(self.plugin.state.link_games_config_migrated)

    async def test_previous_defaults_gain_new_games_in_order(self):
        for flag in ("story_config_migrated", "word_games_config_migrated", "puzzle_games_config_migrated",
                     "expansion_games_config_migrated", "sokoban_games_config_migrated",
                     "reversi_games_config_migrated", "slide_games_config_migrated",
                     "twentyfour_games_config_migrated", "sudoku_games_config_migrated",
                     "link_games_config_migrated", "jungle_games_config_migrated",
                     "blackjack_games_config_migrated", "hanoi_games_config_migrated"):
            setattr(self.plugin.state, flag, True)
        new_flags = ("number_bomb_games_config_migrated", "memory_duel_games_config_migrated",
                     "dots_boxes_games_config_migrated", "idiom_wordle_games_config_migrated",
                     "nonogram_games_config_migrated", "checkers_games_config_migrated",
                     "battleship_games_config_migrated", "mastermind_games_config_migrated",
                     "ultimate_ttt_games_config_migrated", "nine_morris_games_config_migrated")
        for flag in new_flags:
            self.assertFalse(getattr(self.plugin.state, flag), flag)
        # The previous default ended at hanoi; the 0.31–0.35 games are appended
        # in schema order: number_bomb, memory_duel, dots_boxes, idiom_wordle,
        # nonogram, checkers, battleship, mastermind.
        self.plugin.config["games"] = [key for key in GAMES
                                       if key not in ("number_bomb", "memory_duel", "dots_boxes",
                                                      "idiom_wordle", "nonogram", "checkers",
                                                      "battleship", "mastermind", "ultimate_ttt", "nine_morris")]
        await self.plugin.migrate_game_settings()
        migrated = self.plugin.config["games"]
        self.assertEqual(set(migrated), set(GAMES))
        self.assertEqual(migrated.index("number_bomb"), migrated.index("hanoi") + 1)
        self.assertEqual(migrated.index("memory_duel"), migrated.index("number_bomb") + 1)
        self.assertEqual(migrated.index("dots_boxes"), migrated.index("memory_duel") + 1)
        self.assertEqual(migrated.index("idiom_wordle"), migrated.index("dots_boxes") + 1)
        self.assertEqual(migrated.index("nonogram"), migrated.index("idiom_wordle") + 1)
        self.assertEqual(migrated.index("checkers"), migrated.index("nonogram") + 1)
        self.assertEqual(migrated.index("battleship"), migrated.index("checkers") + 1)
        self.assertEqual(migrated.index("mastermind"), migrated.index("battleship") + 1)
        self.assertEqual(migrated.index("ultimate_ttt"), migrated.index("mastermind") + 1)
        self.assertEqual(migrated.index("nine_morris"), migrated.index("ultimate_ttt") + 1)
        for flag in new_flags:
            self.assertTrue(getattr(self.plugin.state, flag), flag)

        # A custom selection is never widened; all four stages still record as run.
        for flag in new_flags:
            setattr(self.plugin.state, flag, False)
        self.plugin.config["games"] = ["number", "gomoku"]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], ["number", "gomoku"])
        for flag in new_flags:
            self.assertTrue(getattr(self.plugin.state, flag), flag)

        # A default that already had number_bomb + memory_duel adds the rest.
        for flag in new_flags:
            setattr(self.plugin.state, flag, False)
        self.plugin.config["games"] = [key for key in GAMES if key not in ("dots_boxes", "idiom_wordle", "nonogram", "checkers", "battleship", "mastermind", "ultimate_ttt", "nine_morris")]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], list(GAMES))

        # One that already had number_bomb but not memory_duel gains the rest in order.
        for flag in new_flags:
            setattr(self.plugin.state, flag, False)
        self.plugin.config["games"] = [key for key in GAMES if key not in ("memory_duel", "dots_boxes", "idiom_wordle", "nonogram", "checkers", "battleship", "mastermind", "ultimate_ttt", "nine_morris")]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], list(GAMES))

        # A default that already had dots_boxes gains the later games in order.
        for flag in new_flags:
            setattr(self.plugin.state, flag, False)
        self.plugin.config["games"] = [key for key in GAMES if key not in ("idiom_wordle", "nonogram", "checkers", "battleship", "mastermind", "ultimate_ttt", "nine_morris")]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], list(GAMES))
        # A 0.33 default (already has idiom_wordle) only gains nonogram + checkers + 0.35 additions.
        for flag in new_flags:
            setattr(self.plugin.state, flag, False)
        self.plugin.config["games"] = [key for key in GAMES if key not in ("nonogram", "checkers", "battleship", "mastermind", "ultimate_ttt", "nine_morris")]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], list(GAMES))
        # A 0.34 default (already has nonogram + checkers) only gains battleship + mastermind.
        for flag in new_flags:
            setattr(self.plugin.state, flag, False)
        self.plugin.config["games"] = [key for key in GAMES if key not in ("battleship", "mastermind", "ultimate_ttt", "nine_morris")]
        await self.plugin.migrate_game_settings()
        self.assertEqual(self.plugin.config["games"], list(GAMES))
        for flag in new_flags:
            self.assertTrue(getattr(self.plugin.state, flag), flag)
    async def test_literary_exchange_appends_without_resetting_progress_and_confirms_replacement(self):
        peer = SimpleNamespace(config={}, companion_room_exchange=AsyncMock())
        self.plugin.link.peer = lambda role, origin: peer if role == "literary_arts" else None
        peer.companion_room_exchange.return_value = [{"id": "one", "title": "雾中车站", "chapter": 1, "body": "这是第一章。"}]
        endpoint = self.base + LITERARY_PATH
        async with self.client.post(endpoint, json={"action": "read", "work": "one", "book": None}) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())["book"]["title"], "雾中车站")
        book = self.plugin.web.novel.book(self.fixture.origin, "person")
        book.position = 1
        book.last_played = book.chapter_id
        second = {"id": "two", "title": "雾中车站", "chapter": 2, "body": "这是第二章。"}
        peer.companion_room_exchange.return_value.append(second)
        async with self.client.post(endpoint, json={"action": "read", "work": "two", "book": "literary-arts-one"}) as response:
            self.assertEqual(response.status, 200)
            state = (await response.json())["book"]
            self.assertEqual((state["id"], state["latest_id"], state["position"]), ("literary-arts-one", "literary-arts-two", 1))
        peer.companion_room_exchange.return_value = [{"id": "else", "title": "别的书", "chapter": 0, "body": "另一篇。"}]
        select = {"action": "read", "work": "else", "book": "literary-arts-two"}
        async with self.client.post(endpoint, json=select) as response:
            self.assertEqual(await response.json(), {"confirm_replace": True})
        self.assertEqual(self.plugin.web.novel.book(self.fixture.origin, "person").chapter_id, "literary-arts-two")
        async with self.client.post(endpoint, json={**select, "replace": True}) as response:
            self.assertEqual((await response.json())["book"]["title"], "别的书")

    async def test_interactive_story_can_be_archived_only_by_its_player(self):
        archive = AsyncMock(return_value={"id": "work", "added": 1})
        peer = SimpleNamespace(config={}, companion_room_exchange=archive, companion_room_writing=AsyncMock(
            return_value={"provider_id": "literary", "language": "简体中文", "style": "轻松"}))
        self.plugin.link.peer = lambda role, origin: peer if role == "literary_arts" else None
        self.plugin.config["writing"] = {"use_literary_arts": True}
        self.plugin.runtime.view.return_value = SimpleNamespace(provider_id="ordinary", persona_id="voice")
        await self.action("start", "roleplay")
        state, _ = await self.action("move", '{"start":true,"role":"邮差"}')
        self.assertTrue(state["room"]["view"]["can_archive"])
        self.assertEqual(self.plugin.runtime.generate.call_args.args[0].provider_id, "literary")
        room_id = state["room"]["id"]
        endpoint = self.base + LITERARY_PATH
        payload = {"action": "archive", "room": room_id}
        async with self.client.post(endpoint, json=payload) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())["id"], "work")
        self.assertEqual(archive.call_args.kwargs["persona"], "voice")
        self.assertEqual(archive.call_args.kwargs["story"]["role"], "邮差")
        self.assertEqual(self.plugin.companion_interactive_story(self.fixture.origin, "person")["role"], "邮差")
        self.assertEqual(self.plugin.companion_interactive_story(self.fixture.origin, "other")["chapters"], [])
        another = self.plugin.web.issue(self.fixture.origin, self.fixture.origin, "other", "其他玩家")
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as other:
            await self.login(other, another)
            async with other.post(endpoint, json=payload) as response:
                self.assertEqual(response.status, 404)
        self.assertEqual(archive.await_count, 1)

    async def test_pause_disconnect_reload_and_restart_keep_progress_and_credential(self):
        await self.action("start", "number")
        self.plugin.state.rooms[self.fixture.origin].data["answer"] = 30
        await self.action("move", "1")
        await self.action("pause")
        before = await self.state()
        await self.action("chat", "等我回来呀")
        self.assertEqual((await self.state())["room"]["phase"], "paused")
        await self.plugin.persist()
        self.plugin.state = Store(self.fixture.folder.name).load()
        await self.plugin.web.stop()
        await self.plugin.web.start()
        port = self.plugin.web.site._server.sockets[0].getsockname()[1]
        self.base = f"http://127.0.0.1:{port}"
        self.plugin.web.base_url = self.base
        await self.login(self.client, self.url)
        after = await self.state()
        self.assertEqual(after["room"]["view"], before["room"]["view"])
        self.assertEqual(after["room"]["id"], before["room"]["id"])
        self.assertEqual(self.plugin.state.rooms[self.fixture.origin].data["answer"], 30)
        await self.action("resume")
        self.assertEqual((await self.state())["room"]["phase"], "playing")

    async def test_other_player_cannot_read_or_replace_the_room(self):
        await self.action("start", "number")
        other = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        self.addAsyncCleanup(other.close)
        url = self.plugin.web.issue(self.fixture.origin, self.fixture.origin, "other", "另一位朋友")
        state = await self.login(other, url)
        self.assertTrue(state["occupied"])
        self.assertIsNone(state["room"])
        self.assertIsNone(state["previous"])
        await self.action("start", "story", expected=403, client=other)
        async with other.post(self.base + "/api/action", json={"action": "stop", "id": uuid.uuid4().hex,
                                                               "room_id": (await self.state())["room"]["id"],
                                                               "revision": (await self.state())["room"]["revision"]}) as response:
            self.assertEqual(response.status, 403)

    async def test_invalid_credentials_cross_site_posts_and_non_json_fail(self):
        async with aiohttp.ClientSession() as stranger:
            async with stranger.get(self.base + "/api/state") as response:
                self.assertEqual(response.status, 401)
            async with stranger.post(self.base + "/api/session", json={"token": "x" * 43}) as response:
                self.assertEqual(response.status, 401)
        async with self.client.post(self.base + "/api/action", json={}, headers={"Origin": "https://foreign.example"}) as response:
            self.assertEqual(response.status, 403)
        async with self.client.post(self.base + "/api/action", data="action=stop") as response:
            self.assertEqual(response.status, 415)
        async with self.client.get(self.base + "/") as response:
            self.assertEqual(response.status, 200)
        async with self.client.get(self.base + "/assets/app.js") as response:
            self.assertEqual(response.status, 200)
        async with self.client.get(self.base + "/assets/%2e%2e/main.py") as response:
            self.assertEqual(response.status, 404)

    async def test_expired_invite_and_revoked_conversation_deny_access(self):
        await self.action("start", "number")
        _, access = self.plugin.web.access(urlsplit(self.url).fragment)
        access.expires = time.time() - 1
        async with self.client.get(self.base + "/api/state") as response:
            self.assertEqual(response.status, 401)
        access.expires = time.time() + 60
        self.assertEqual(await self.plugin.companion_clear(self.fixture.origin, persona=""), "cleared")
        async with self.client.get(self.base + "/api/state") as response:
            self.assertEqual(response.status, 401)

    async def test_stale_unclaimed_invitation_explains_how_to_return(self):
        origin = self.fixture.origin
        now = time.time()
        room = Room(origin, origin, "number", "invite", now - 60, now - 1)
        self.plugin.state.rooms[origin] = room
        url = self.plugin.web.issue(origin, origin, invitation=room.uid, game="number")
        async with self.client.post(self.base + "/api/session", json={"token": urlsplit(url).fragment}) as response:
            self.assertEqual(response.status, 401)
            self.assertIn("/play", (await response.json())["error"])
            self.assertNotIn("play_room", response.cookies)

    async def test_web_poll_reports_unchanged_and_a_stale_tab_cannot_send_to_another_session(self):
        async with self.client.get(self.base + "/api/state", params={"since": ""}) as response:
            initial = await response.json()
        version = initial["state_id"]
        async with self.client.get(self.base + "/api/state", params={"since": version}) as response:
            brief = await response.json()
        self.assertEqual(set(brief), {"unchanged", "state_id", "stamp"})
        self.assertTrue(brief["unchanged"])
        await self.action("chat", "这条会改变阅读状态。")
        async with self.client.get(self.base + "/api/state", params={"since": version}) as response:
            updated = await response.json()
        self.assertNotEqual(updated["state_id"], version)
        self.assertTrue(any(item["text"] == "这条会改变阅读状态。" for item in updated["messages"]))
        other_link = self.plugin.web.issue("test:FriendMessage:someone", "test:FriendMessage:someone", "someone", "另一位")
        await self.login(self.client, other_link)
        old = {"id": uuid.uuid4().hex, "action": "chat", "value": "上一个会话没发出去的内容"}
        async with self.client.post(self.base + "/api/action", json=old,
                                    params={"conversation": initial["conversation_id"]}) as response:
            self.assertEqual(response.status, 409)
        self.assertEqual((await self.state())["messages"], [])

    async def test_paused_story_expiry_keeps_public_chapters(self):
        await self.action("start", "serial_story")
        active, _ = await self.action("move", '{"start":true}')
        paused, _ = await self.action("pause")
        room = self.plugin.state.rooms[self.fixture.origin]
        self.plugin.state.expire(room.expires)
        # This fixture expires the room and invitation at different lifecycle steps.
        link = self.plugin.web.issue(self.fixture.origin, self.fixture.origin, "person", "朋友")
        state = await self.login(self.client, link)
        self.assertIsNone(state["room"])
        self.assertEqual(state["previous"]["id"], paused["room"]["id"])
        self.assertEqual(state["previous"]["view"]["chapters"], active["room"]["view"]["chapters"])
        self.assertEqual(state["previous"]["outcome"], "stopped")

    async def test_web_stop_settles_sudoku_status_and_clears_the_table(self):
        started, _ = await self.action("start", "sudoku")
        self.assertEqual(started["room"]["view"]["status"], "ready")
        stopped, _ = await self.action("stop")
        self.assertIsNone(stopped["room"])
        self.assertEqual(stopped["previous"]["outcome"], "stopped")
        self.assertEqual(stopped["previous"]["view"]["status"], "stopped")
        self.assertIsNone((await self.state())["room"])

    async def test_paused_link_match_expiry_settles_game_status(self):
        started, _ = await self.action("start", "link_match")
        paused, _ = await self.action("pause")
        self.assertEqual(paused["room"]["phase"], "paused")
        room = self.plugin.state.rooms[self.fixture.origin]
        self.plugin.state.expire(room.expires)
        link = self.plugin.web.issue(self.fixture.origin, self.fixture.origin, "person", "朋友")
        await self.login(self.client, link)
        state = await self.state()
        self.assertIsNone(state["room"])
        self.assertEqual(state["previous"]["id"], started["room"]["id"])
        self.assertEqual(state["previous"]["outcome"], "stopped")
        self.assertEqual(state["previous"]["view"]["status"], "stopped")

    async def test_disabled_paused_game_releases_table_and_can_be_restored(self):
        await self.plugin.migrate_game_settings()
        started, _ = await self.action("start", "number")
        await self.action("pause")
        self.plugin.config["games"] = ["story", None, {}, "story"]
        await self.plugin.initialize()
        self.assertEqual(self.plugin.games(), ["story"])
        self.assertIsNone((await self.state())["room"])
        room_id = started["room"]["id"]
        archived = self.plugin.state.retired_rooms[room_id]
        self.assertEqual(archived.phase, "paused")
        self.plugin.config["games"].append("number")
        self.plugin.state.restore_available_rooms(self.plugin.games(), time.time())
        restored = (await self.state())["room"]
        self.assertEqual(restored["id"], room_id)
        self.assertEqual(restored["view"], started["room"]["view"])

    async def test_minesweeper_actual_http_pause_resume_freezes_elapsed(self):
        await self.action("start", "minesweeper")
        origin = self.fixture.origin
        first, _ = await self.action("move", json.dumps({"action": "reveal", "index": 40}))
        self.assertEqual(first["room"]["phase"], "playing")
        self.assertTrue(first["room"]["view"]["started"])
        room = self.plugin.state.rooms[origin]
        # Pin a known amount of accrued play time instead of waiting ten seconds.
        room.data["started_at"] = time.time() - 10.0
        started_before_pause = room.data["started_at"]
        paused, _ = await self.action("pause")
        self.assertEqual(paused["room"]["phase"], "paused")
        room = self.plugin.state.rooms[origin]
        paused_at = room.data["paused_at"]
        self.assertIsNotNone(paused_at)
        paused_elapsed = paused["room"]["view"]["elapsed"]
        self.assertGreaterEqual(paused_elapsed, 10)
        self.assertEqual(paused["room"]["view"]["status"], "playing")
        self.assertTrue(paused["room"]["view"]["started"])
        await asyncio.sleep(1.2)
        during = await self.state()
        self.assertEqual(during["room"]["phase"], "paused")
        self.assertEqual(during["room"]["view"]["elapsed"], paused_elapsed)
        self.assertEqual(self.plugin.state.rooms[origin].data["paused_at"], paused_at)
        # Pausing again while already paused must not move the marker or duplicate hooks.
        again, _ = await self.action("pause")
        self.assertEqual(again["room"]["view"]["elapsed"], paused_elapsed)
        self.assertEqual(self.plugin.state.rooms[origin].data["paused_at"], paused_at)
        resumed, _ = await self.action("resume")
        resume_done = time.time()
        self.assertEqual(resumed["room"]["phase"], "playing")
        room = self.plugin.state.rooms[origin]
        self.assertIsNone(room.data["paused_at"])
        pause_shift = room.data["started_at"] - started_before_pause
        self.assertGreaterEqual(pause_shift, 1.0)
        self.assertLessEqual(pause_shift, resume_done - paused_at)
        self.assertGreaterEqual(resumed["room"]["view"]["elapsed"], paused_elapsed)
        self.assertLessEqual(resumed["room"]["view"]["elapsed"], paused_elapsed + 1)
        self.assertEqual(resumed["room"]["view"]["best_times"],
                         {"easy": None, "standard": None, "expert": None})
        await asyncio.sleep(1.05)
        later = await self.state()
        self.assertGreater(later["room"]["view"]["elapsed"], paused_elapsed)
        self.assertEqual(later["room"]["view"]["status"], "playing")
        self.assertEqual(later["room"]["view"]["started_at"], room.data["started_at"])
        self.assertGreater(later["room"]["view"]["started_at"], started_before_pause)

    async def test_minesweeper_idle_expiry_pauses_with_frozen_clock_then_resumes(self):
        await self.action("start", "minesweeper")
        origin = self.fixture.origin
        await self.action("move", json.dumps({"action": "reveal", "index": 40}))
        room = self.plugin.state.rooms[origin]
        room.data["started_at"] = time.time() - 6.0
        started_before_pause = room.data["started_at"]
        room.expires = time.time() - 1.0
        now = time.time()
        self.assertEqual(self.plugin.state.expire(now, self.plugin.game_registry), [origin])
        room = self.plugin.state.rooms[origin]
        self.assertEqual(room.phase, "paused")
        paused_at = room.data["paused_at"]
        self.assertIsNotNone(paused_at)
        self.assertEqual(paused_at, now)
        frozen = (await self.state())["room"]["view"]["elapsed"]
        self.assertGreaterEqual(frozen, 6)
        await asyncio.sleep(1.05)
        still = await self.state()
        self.assertEqual(still["room"]["phase"], "paused")
        self.assertEqual(still["room"]["view"]["elapsed"], frozen)
        resumed, _ = await self.action("resume")
        self.assertEqual(resumed["room"]["phase"], "playing")
        room = self.plugin.state.rooms[origin]
        self.assertIsNone(room.data["paused_at"])
        self.assertGreater(room.data["started_at"], started_before_pause)
        self.assertGreaterEqual(resumed["room"]["view"]["elapsed"], frozen)
        await asyncio.sleep(1.05)
        self.assertGreater((await self.state())["room"]["view"]["elapsed"], frozen)

    async def test_minesweeper_saved_playing_room_pauses_with_hook_on_initialize(self):
        await self.action("start", "minesweeper")
        origin = self.fixture.origin
        await self.action("move", json.dumps({"action": "reveal", "index": 40}))
        room = self.plugin.state.rooms[origin]
        room.data["started_at"] = time.time() - 12.0
        saved_start = room.data["started_at"]
        await self.plugin.persist()
        self.plugin.state = Store(self.fixture.folder.name).load()
        self.assertIsNone(self.plugin.state.rooms[origin].data.get("paused_at"))
        await self.plugin.initialize()
        current = self.plugin.state.rooms[origin]
        self.assertEqual(current.phase, "paused")
        self.assertIsNotNone(current.data["paused_at"])
        frozen = (await self.state())["room"]["view"]["elapsed"]
        self.assertGreaterEqual(frozen, 12)
        self.assertLess(frozen, 15)
        await asyncio.sleep(1.05)
        self.assertEqual((await self.state())["room"]["view"]["elapsed"], frozen)
        resumed, _ = await self.action("resume")
        self.assertEqual(resumed["room"]["phase"], "playing")
        current = self.plugin.state.rooms[origin]
        self.assertIsNone(current.data["paused_at"])
        self.assertGreater(current.data["started_at"], saved_start)
        self.assertLess(abs(current.data["started_at"] - saved_start), 5.0)
        await asyncio.sleep(1.05)
        self.assertGreater((await self.state())["room"]["view"]["elapsed"], frozen)

    async def test_security_headers_protect_pages_errors_and_keep_existing_cookie(self):
        for path, expected in (("/", 200), ("/assets/app.js", 200), ("/assets/missing.js", 404)):
            async with self.client.get(self.base + path) as response:
                self.assertEqual(response.status, expected)
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response.headers["X-Frame-Options"], "DENY")
                self.assertIn("script-src 'self'", response.headers["Content-Security-Policy"])
        async with self.client.get(self.base + "/api/state") as response:
            self.assertEqual(response.status, 200)
        async with self.client.get(self.base + "/api/state", headers={"Sec-Fetch-Site": "cross-site"}) as response:
            self.assertEqual(response.status, 403)

    async def test_pwa_assets_are_served_with_manifest_and_icon_types(self):
        async with self.client.get(self.base + "/") as response:
            page = await response.text()
        self.assertIn('rel="manifest" href="./assets/manifest.webmanifest"', page)
        self.assertIn('href="./assets/icon.svg"', page)
        self.assertIn('href="./assets/apple-touch-icon.png"', page)
        for path, expected_type in (
                ("/assets/manifest.webmanifest", "application/manifest+json"),
                ("/assets/icon.svg", "image/svg+xml"),
                ("/assets/icon-192.png", "image/png"),
                ("/assets/apple-touch-icon.png", "image/png"),
                ("/assets/favicon.ico", None)):
            async with self.client.get(self.base + path) as response:
                self.assertEqual(response.status, 200, path)
                content_type = response.headers["Content-Type"].split(";")[0]
                if expected_type is not None:
                    self.assertEqual(content_type, expected_type, path)
                else:
                    self.assertIn(content_type, {"image/x-icon", "image/vnd.microsoft.icon", "image/ico"})
                self.assertGreater(len(await response.read()), 500, path)
        async with self.client.get(self.base + "/assets/manifest.webmanifest") as response:
            manifest = await response.json(content_type=None)
        self.assertEqual(manifest["start_url"], "../")
        self.assertEqual(manifest["scope"], "../")
        self.assertTrue(any(icon["sizes"] == "512x512" for icon in manifest["icons"]))

    async def test_034_interface_dialogs_and_assets_are_wired(self):
        async with self.client.get(self.base + "/") as response:
            page = await response.text()
        for marker in (
                'id="experience-dialog"', 'id="experience-toggle"', 'id="library-experience"',
                'id="experience-sound"', 'id="experience-haptics"', 'id="experience-done"',
                'id="help-dialog"', 'id="help-close"', 'id="help-done"',
                'id="abandon-dialog"', 'id="abandon-copy"',
                'href="./assets/feedback.css"', 'href="./assets/help.css"',
                'href="./assets/games-nonogram.css"', 'href="./assets/games-checkers.css"'):
            self.assertIn(marker, page)
        for path in (
                "/assets/feedback.js", "/assets/feedback.css", "/assets/help.css",
                "/assets/games/nonogram.js", "/assets/games-nonogram.css",
                "/assets/games/checkers.js", "/assets/games-checkers.css"):
            async with self.client.get(self.base + path) as response:
                self.assertEqual(response.status, 200, path)
                self.assertGreater(len(await response.read()), 500, path)
        async with self.client.get(self.base + "/assets/app.js") as response:
            app = await response.text()
        for marker in ("openHelp", "helpRuleText", "createFeedback",
                       "从「${currentName}」换到「${game.name}」？"):
            self.assertIn(marker, app)
        async with self.client.get(self.base + "/assets/game-picker.js") as response:
            picker = await response.text()
        for marker in ("library-eligible-toggle", "onlyEligible", "显示全部", "仅看可开桌"):
            self.assertIn(marker, picker)
        async with self.client.get(self.base + "/assets/game-room.js") as response:
            room = await response.text()
        for marker in ('id = "room-help"', "abandon-dialog", "开新一局", "放弃本局"):
            self.assertIn(marker, room)

    async def test_multiple_invites_cannot_run_parallel_chat_for_one_player(self):
        from astrbot_plugin_play_together.prompts import WEB_CHAT_SYSTEM
        entered, release = asyncio.Event(), asyncio.Event()
        async def generate(view, system, data):
            if system == WEB_CHAT_SYSTEM:
                entered.set()
                await release.wait()
            return "接住刚才这句话。"
        self.plugin.runtime.generate.side_effect = generate
        task = asyncio.create_task(self.action("chat", "第一句话"))
        await asyncio.wait_for(entered.wait(), 2)
        try:
            other_url = self.plugin.web.issue(self.fixture.origin, self.fixture.origin, "person", "朋友")
            async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as other:
                await self.login(other, other_url)
                await self.action("chat", "另一个链接的第二句话", client=other, expected=409)
            self.plugin.runtime.generate.assert_awaited_once()
        finally:
            release.set()
            await asyncio.wait_for(task, 2)
        await self.action("chat", "正常接着聊")
        self.assertEqual(self.plugin.runtime.generate.await_count, 2)

    async def test_oversized_action_is_rejected_before_model_work(self):
        self.plugin.runtime.generate.reset_mock()
        await self.action("chat", "字" * 4001, expected=400)
        self.plugin.runtime.generate.assert_not_awaited()
        await self.action("chat", "正常聊天不受影响")

    async def test_link_command_and_model_tool_can_open_the_same_chat_room(self):
        event = self.fixture.event("/play_web")
        results = [result async for result in self.plugin.web_room(event)]
        self.assertTrue(results)
        self.assertFalse(self.plugin.state.rooms)
        await self.action("start", "number")
        reply = await self.plugin.model_turn(self.fixture.event("给我网页链接"), "web")
        self.assertIn(self.base + "/#", reply)
        url = reply.splitlines()[-1]
        state = await self.login(self.client, url)
        self.assertEqual(state["room"]["id"], self.plugin.state.rooms[self.fixture.origin].uid)

    async def test_web_bind_failure_does_not_claim_chat_or_start_a_game(self):
        from astrbot_plugin_play_together.web_service import WebService
        port = self.plugin.web.site._server.sockets[0].getsockname()[1]
        self.plugin.config["web_port"] = port
        other = WebService(self.plugin)
        await other.start()
        self.assertFalse(other.available)
        self.assertEqual(other.error, "OSError")
        self.plugin.web = other
        results = [result async for result in self.plugin.play(self.fixture.event("/play"), "number")]
        self.assertTrue(results)
        self.assertFalse(self.plugin.state.rooms)
        self.assertFalse(hasattr(self.plugin, "game_input"))

    async def test_group_member_link_sees_result_from_shared_group_origin(self):
        await self.action("start", "number")
        room = self.plugin.state.rooms[self.fixture.origin]
        self.plugin.state.rooms.pop(self.fixture.origin)
        room.scope = "test:group:room@chatroom"
        room.origin = "test:GroupMessage:account|group|room%40chatroom"
        self.plugin.state.rooms[room.scope] = room
        url = self.plugin.web.issue(room.scope, "test:GroupMessage:account|group|room%40chatroom|person", "person", "朋友")
        await self.login(self.client, url)
        finished, _ = await self.action("concede")
        self.assertEqual(finished["previous"]["id"], room.uid)
        self.assertEqual(finished["previous"]["outcome"], "bot_won")
        replay, _ = await self.action("again")
        self.assertEqual(replay["room"]["game"], "number")

    async def test_conversation_continues_before_after_and_across_games(self):
        lobby, _ = await self.action("chat", "先坐一会儿，不急着开局。")
        self.assertIsNone(lobby["room"])
        self.assertTrue(lobby["can_chat"])
        self.assertEqual(lobby["messages"][0]["text"], "先坐一会儿，不急着开局。")
        await self.action("start", "number")
        room = self.plugin.state.rooms[self.fixture.origin]
        revision, data = room.revision, copy.deepcopy(room.data)
        await self.action("chat", "还记得刚才说的话吗？")
        self.assertEqual(room.revision, revision)
        self.assertEqual(room.data, data)
        await self.action("concede")
        after, _ = await self.action("chat", "这回先让你得意一下。")
        self.assertTrue(after["can_chat"])
        self.assertIsNone(after["room"])
        switched, _ = await self.action("start", "story")
        transcript = json.dumps(switched["messages"], ensure_ascii=False)
        self.assertIn("先坐一会儿", transcript)
        self.assertIn("这回先让你得意一下", transcript)
        await self.plugin.persist()
        self.plugin.state = Store(self.fixture.folder.name).load()
        url = self.plugin.web.issue(self.fixture.origin, self.fixture.origin, "person", "朋友")
        restored = await self.login(self.client, url)
        self.assertEqual(restored["messages"], switched["messages"])
        self.assertFalse(self.fixture.messages)

    async def test_game_ai_hook_does_not_run_for_chat_hint_or_pause(self):
        from unittest.mock import patch

        async def add_ai_step(data, turn, job, speak):
            data["ai_steps"] = data.get("ai_steps", 0) + 1
            return turn

        with patch.object(GAMES["number"], "complete", side_effect=add_ai_step):
            await self.action("start", "number")
            await self.action("chat", "先聊两句。")
            await self.action("hint")
            await self.action("pause")
            room = self.plugin.state.rooms[self.fixture.origin]
            self.assertEqual(room.data["ai_steps"], 1)
            self.assertEqual(room.phase, "paused")

    async def test_web_companion_keeps_its_model_when_platform_chat_is_busy(self):
        from astrbot.api.provider import ProviderRequest
        await self.plugin.normal_request(self.fixture.event("正常聊点别的"), ProviderRequest(prompt="正常聊点别的"))
        self.plugin.runtime.generate.reset_mock()
        state, _ = await self.action("chat", "小屋里也聊两句吧。")
        self.plugin.runtime.generate.assert_awaited_once()
        self.assertIn("小鸭子", state["messages"][-1]["text"])

    async def test_platform_invitation_and_legacy_commands_never_operate_the_game(self):
        event = self.fixture.event("/play number")
        results = [result async for result in self.plugin.play(event, "number")]
        self.assertTrue(results)
        self.assertFalse(self.plugin.state.rooms)
        self.assertEqual(list(self.plugin.state.accesses.values())[-1].game, "number")
        self.assertFalse(event.is_stopped())
        await self.action("start", "number")
        room = copy.deepcopy(self.plugin.state.rooms[self.fixture.origin])
        for handler in (self.plugin.pause, self.plugin.resume, self.plugin.stop, self.plugin.hint):
            replies = [result async for result in handler(self.fixture.event("/play_action"))]
            self.assertTrue(replies)
        for text in ("17", "我猜17", "石头", "接：猫出门了", "暂停游戏", "不玩了"):
            event = self.fixture.event(text)
            from astrbot.api.provider import ProviderRequest
            await self.plugin.normal_request(event, ProviderRequest(prompt=text))
            self.assertFalse(event.is_stopped())
        current = self.plugin.state.rooms[self.fixture.origin]
        self.assertEqual(current.uid, room.uid)
        self.assertEqual(current.revision, room.revision)
        self.assertEqual(current.data, room.data)
        result = await self.plugin.model_turn(self.fixture.event("我猜17"), "move", "17")
        self.assertIn("网页", result)
        self.assertEqual(current.data, room.data)

    async def test_proactive_invite_opens_a_web_room_without_chat_acceptance(self):
        await self.plugin.auto_invite()
        self.assertEqual(len(self.fixture.messages), 1)
        line = self.fixture.messages[0][1]
        url = line.splitlines()[-1]
        state = await self.login(self.client, url)
        self.assertEqual(state["room"]["phase"], "invite")
        self.assertTrue(state["can_chat"])
        state, _ = await self.action("chat", "先问问你怎么玩。")
        self.assertEqual(state["room"]["phase"], "invite")
        state, _ = await self.action("start")
        self.assertEqual(state["room"]["phase"], "playing")
        self.assertEqual(len(self.fixture.messages), 1)

    async def test_recommended_game_does_not_replace_an_existing_room(self):
        await self.action("start", "number")
        old = copy.deepcopy(self.plugin.state.rooms[self.fixture.origin])
        link = await self.plugin.room_link(self.fixture.event("/play story"), "story")
        state = await self.login(self.client, link)
        self.assertEqual(state["suggested_game"], "story")
        self.assertEqual(state["room"]["id"], old.uid)
        self.assertEqual(self.plugin.state.rooms[self.fixture.origin].data, old.data)

    async def test_playing_consumes_invitation_recommendation_and_result_survives_idle_invite(self):
        origin = self.fixture.origin
        link = await self.plugin.room_link(self.fixture.event("/play number"), "number")
        await self.login(self.client, link)
        started, _ = await self.action("start", "coin_cast")
        self.assertEqual(started["suggested_game"], "")
        for _ in range(6):
            await self.action("move", "[3,3,3]")
        result = (await self.state())["previous"]
        self.assertEqual(result["view"]["primary"]["name"], "乾")
        # A platform invitation is a choice and holds no seat.
        now = time.time()
        self.plugin.state.rooms[origin] = Room(origin, origin, "number", "invite", now, now + 60)
        state = await self.state()
        self.assertFalse(state["occupied"])
        self.assertTrue(state["can_start"])
        self.assertEqual(state["previous"]["id"], result["id"])
        restarted, _ = await self.action("again", "coin_cast")
        self.assertEqual(restarted["room"]["game"], "coin_cast")

    async def test_saved_chat_game_migrates_to_paused_web_room(self):
        await self.action("start", "number")
        room = self.plugin.state.rooms[self.fixture.origin]
        room.channel = "chat"
        before = copy.deepcopy(room.data)
        await self.plugin.initialize()
        current = self.plugin.state.rooms[self.fixture.origin]
        self.assertEqual(current.phase, "paused")
        self.assertEqual(current.channel, "web")
        self.assertEqual(current.uid, room.uid)
        self.assertEqual(current.data, before)
        self.assertFalse(self.fixture.messages)

    async def test_reverse_proxy_path_cookie_and_origin(self):
        self.plugin.web.path = "/play/"
        self.plugin.web.base_url = "https://example.com/play"
        async with self.client.post(self.base + "/api/session", json={"token": urlsplit(self.url).fragment},
                                    headers={"Origin": "https://example.com"}) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.cookies["play_room"]["path"], "/play/")
            self.assertTrue(response.cookies["play_room"]["secure"])
        self.plugin.web.base_url = self.base

    async def test_slow_ai_cannot_commit_into_a_new_room(self):
        await self.action("start", "number")
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow(*args):
            started.set()
            await release.wait()
            return "这句话不应该跑进下一局。"

        self.plugin.runtime.generate.side_effect = slow
        task = asyncio.create_task(self.action("chat", "等我想一想", expected=409))
        await asyncio.wait_for(started.wait(), 2)
        self.plugin.create_room(self.fixture.origin, self.fixture.origin, "coin_cast", "person", "朋友")
        release.set()
        # The interrupted HTTP operation is rejected, rather than counted as committed.
        await task
        await self.fixture.drain()
        state = await self.state()
        self.assertEqual(state["room"]["game"], "coin_cast")
        self.assertNotIn("不应该", json.dumps(state, ensure_ascii=False))

    async def test_a_new_game_and_autonomous_ai_need_no_transport_changes(self):
        class CounterGame(Game):
            name = "合作计数"
            aliases = {"合作计数"}
            category = GameCategory("cooperative", "合作游戏", 40)

            def start(self, config, rng):
                return {"count": 0}

            def opening(self, data):
                return Turn("我先来添第一笔。")

            def public(self, data, viewer="human"):
                return {"text": f"一起记下了 {data['count']} 笔"}

            def accepts(self, text):
                return text == "+1"

            def advance(self, data, text, rng):
                data["count"] += 1
                return Turn("轮到我啦。")

            def hint(self, data):
                return Turn("我们轮流加一。")

            def ai_delay(self, data):
                return 0.01 if data["count"] % 2 == 0 else None

            async def ai_turn(self, data, rng, speak):
                data["count"] += 1
                return Turn("我添好一笔，等你。")

        register_game("counter_test", CounterGame())
        self.addCleanup(GAMES.pop, "counter_test")
        self.plugin.config["games"] = ["counter_test"]
        game = (await self.state())["games"][0]
        self.assertEqual((game["category_id"], game["category"], game["category_order"]), ("cooperative", "合作游戏", 40))
        await self.action("start", "counter_test")
        for _ in range(40):
            if self.plugin.state.rooms[self.fixture.origin].data["count"] == 1:
                break
            await asyncio.sleep(0.01)
        await self.fixture.drain()
        self.assertEqual((await self.state())["room"]["view"]["text"], "一起记下了 1 笔")
        await self.action("move", "+1")
        for _ in range(40):
            if self.plugin.state.rooms[self.fixture.origin].data["count"] == 3:
                break
            await asyncio.sleep(0.01)
        await self.fixture.drain()
        self.assertEqual((await self.state())["room"]["view"]["text"], "一起记下了 3 笔")

    async def wait_for_human(self):
        for _ in range(150):
            state = await self.state()
            if not state["busy"] and (not state["room"] or state["room"]["view"].get("next") != "ai"):
                return state
            await asyncio.sleep(.02)
        self.fail("AI did not finish its board turn")

    async def test_gomoku_actual_http_turns_pause_resume_and_win(self):
        state, _ = await self.action("start", "gomoku")
        self.assertEqual(state["room"]["controls"]["type"], "custom")
        state, body = await self.action("move", json.dumps({"x": 7, "y": 7}))
        self.assertEqual(state["room"]["view"]["next"], "ai")
        state = await self.wait_for_human()
        self.assertEqual(state["room"]["view"]["move_count"], 2)
        await self.action("move", body=body)
        self.assertEqual((await self.state())["room"]["view"]["move_count"], 2)
        await self.action("pause")
        await self.plugin.persist()
        self.plugin.state = Store(self.fixture.folder.name).load()
        await self.action("resume")
        room = self.plugin.state.rooms[self.fixture.origin]
        room.data["board"] = [[0] * 15 for _ in range(15)]
        room.data["board"][0][:4] = [1] * 4
        room.data["next"] = "human"
        won, _ = await self.action("move", json.dumps({"x": 4, "y": 0}))
        self.assertIsNone(won["room"])
        self.assertEqual(won["previous"]["outcome"], "user_won")
        self.assertEqual(len(won["previous"]["view"]["winning"]), 5)
        self.assertFalse(self.fixture.messages)

    async def test_retired_game_keeps_chat_and_old_invitation_can_start_another_game(self):
        origin = self.fixture.origin
        now = time.time()
        room = Room(origin, origin, "retired_test", "playing", now, now + 120, player_id="person")
        room.record("ai", "刚才聊到的内容", "chat")
        self.plugin.state.rooms[origin] = room
        invite = Room("another-scope", origin, "retired_test", "invite", now, now + 120)
        self.plugin.state.rooms[invite.scope] = invite
        old_link = self.plugin.web.issue(invite.scope, origin, invitation=invite.uid, game="retired_test")
        self.plugin.config["games"] = ["number", "gomoku", "retired_test"]
        await self.plugin.persist()
        self.plugin.state = Store(self.fixture.folder.name).load()
        await self.plugin.initialize()

        state = await self.state()
        self.assertIsNone(state["room"])
        self.assertIsNone(state["previous"])
        self.assertEqual([game["key"] for game in state["games"]], ["number", "gomoku"])
        self.assertIn("刚才聊到的内容", [message["text"] for message in state["messages"]])
        saved = Store(self.fixture.folder.name).load()
        self.assertEqual(saved.retired_rooms[room.uid].game, "retired_test")
        saved.expire(saved.retired_rooms[room.uid].expires)
        self.assertFalse(saved.retired_rooms)
        await self.action("start", "retired_test", expected=400)
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as invited:
            state = await self.login(invited, old_link)
            self.assertTrue(state["can_start"])
            self.assertEqual(state["suggested_game"], "")
            started, _ = await self.action("start", "number", client=invited)
            self.assertEqual(started["room"]["game"], "number")
        self.assertEqual(await self.plugin.companion_clear(origin, persona=""), "cleared")
        self.assertFalse(Store(self.fixture.folder.name).load().retired_rooms)

    async def test_xiangqi_archive_restores_original_board_and_allows_play(self):
        started, _ = await self.action("start", "象棋")
        self.assertEqual(started["room"]["game"], "xiangqi")
        self.assertEqual(len(started["room"]["view"]["legal_moves"]), 44)
        await self.action("move", json.dumps({"from": [0, 6], "to": [0, 5]}))
        state = await self.wait_for_human()
        existing = state["room"]
        self.assertEqual(existing["view"]["move_count"], 2)
        self.plugin.state.retire_unavailable_games(GAMES.keys() - {"xiangqi"}, time.time())
        await self.plugin.persist()
        self.plugin.state = Store(self.fixture.folder.name).load()
        await self.plugin.initialize()
        restored = (await self.state())["room"]
        self.assertEqual((restored["id"], restored["phase"]), (existing["id"], "paused"))
        self.assertEqual(restored["view"]["board"], existing["view"]["board"])
        self.assertFalse(self.plugin.state.retired_rooms)
        resumed, _ = await self.action("resume")
        self.assertEqual(resumed["room"]["phase"], "playing")

    async def test_catalog_contains_only_enabled_games_and_shared_categories(self):
        games = {item["key"]: item for item in (await self.state())["games"]}
        self.assertEqual(set(games), {"number", "idiom_chain", "idiom_picture", "story", "serial_story",
                                      "roleplay", "merge_2048", "memory_match", "minesweeper", "sokoban",
                                      "slide_puzzle", "twentyfour", "sudoku", "link_match", "jungle_chess", "gomoku",
                                      "xiangqi", "connect_four", "reversi",
                                      "coin_cast", "fortune", "blackjack", "hanoi", "number_bomb", "memory_duel",
                                      "dots_boxes", "idiom_wordle", "nonogram", "checkers", "battleship", "mastermind",
                                      "ultimate_ttt", "nine_morris"})
        self.assertEqual(games["gomoku"]["category_id"], games["xiangqi"]["category_id"])
        self.assertEqual(games["connect_four"]["category_id"], games["gomoku"]["category_id"])
        self.assertEqual(games["reversi"]["category_id"], games["gomoku"]["category_id"])
        self.assertEqual(games["jungle_chess"]["category_id"], games["gomoku"]["category_id"])
        self.assertEqual(games["blackjack"]["category_id"], "casual")
        self.assertEqual(games["hanoi"]["category_id"], "puzzle")
        self.assertEqual(games["story"]["category_id"], "story")
        self.assertEqual(games["merge_2048"]["category_id"], "puzzle")
        self.assertEqual(games["memory_match"]["category_id"], "puzzle")
        self.assertEqual(games["minesweeper"]["category_id"], "puzzle")
        self.assertEqual(games["sokoban"]["category_id"], "puzzle")
        self.assertEqual(games["slide_puzzle"]["category_id"], "puzzle")
        self.assertEqual(games["twentyfour"]["category_id"], "puzzle")
        self.assertEqual(games["sudoku"]["category_id"], "puzzle")
        self.assertEqual(games["link_match"]["category_id"], "puzzle")
        self.assertIn("扫雷", games["minesweeper"]["aliases"])
        self.assertIn("推箱子", games["sokoban"]["aliases"])
        self.assertIn("数字华容道", games["slide_puzzle"]["aliases"])
        self.assertIn("24点", games["twentyfour"]["aliases"])
        self.assertIn("数独", games["sudoku"]["aliases"])
        self.assertIn("连连看", games["link_match"]["aliases"])
        self.assertIn("斗兽棋", games["jungle_chess"]["aliases"])
        self.assertIn("blackjack", games["blackjack"]["aliases"])
        self.assertIn("hanoi", games["hanoi"]["aliases"])
        self.assertIn("数字炸弹", games["number_bomb"]["aliases"])
        self.assertIn("记忆对决", games["memory_duel"]["aliases"])
        self.assertIn("点格棋", games["dots_boxes"]["aliases"])
        self.assertIn("成语密语", games["idiom_wordle"]["aliases"])
        self.assertIn("数织", games["nonogram"]["aliases"])
        self.assertIn("西洋跳棋", games["checkers"]["aliases"])
        self.assertIn("海战棋", games["battleship"]["aliases"])
        self.assertIn("猜珠", games["mastermind"]["aliases"])
        self.assertIn("终极井字棋", games["ultimate_ttt"]["aliases"])
        self.assertIn("九子棋", games["nine_morris"]["aliases"])
        self.assertEqual(games["number_bomb"]["category_id"], games["blackjack"]["category_id"])
        self.assertEqual(games["memory_duel"]["category_id"], "puzzle")
        self.assertEqual(games["dots_boxes"]["category_id"], games["gomoku"]["category_id"])
        self.assertEqual(games["idiom_wordle"]["category_id"], games["idiom_chain"]["category_id"])
        self.assertEqual(games["nonogram"]["category_id"], "puzzle")
        self.assertEqual(games["checkers"]["category_id"], games["gomoku"]["category_id"])
        self.assertTrue(games["checkers"]["pvp"])
        self.assertFalse(games["nonogram"]["pvp"])
        self.assertEqual(games["battleship"]["category_id"], "casual")
        self.assertEqual(games["mastermind"]["category_id"], "puzzle")
        self.assertFalse(games["battleship"]["pvp"])
        self.assertFalse(games["mastermind"]["pvp"])
        self.assertEqual(games["ultimate_ttt"]["category_id"], games["gomoku"]["category_id"])
        self.assertTrue(games["ultimate_ttt"]["pvp"])
        self.assertEqual(games["ultimate_ttt"]["icon"], "九")
        self.assertEqual(games["nine_morris"]["category_id"], games["gomoku"]["category_id"])
        self.assertTrue(games["nine_morris"]["pvp"])
        self.assertEqual(games["nine_morris"]["icon"], "子")
        self.assertIn("四子棋", games["connect_four"]["aliases"])
        self.assertIn("黑白棋", games["reversi"]["aliases"])
        self.assertIn("象棋", games["xiangqi"]["aliases"])
        self.plugin.config["games"] = ["xiangqi", "xiangqi", "unavailable"]
        self.assertEqual([item["key"] for item in (await self.state())["games"]], ["xiangqi"])

    async def test_pause_interrupts_slow_ai_without_late_move_then_resumes(self):
        from unittest.mock import patch
        started, release = asyncio.Event(), asyncio.Event()
        game = GAMES["gomoku"]
        original = game.ai_turn

        async def slow_ai(data, rng, speak):
            started.set()
            await release.wait()
            return await original(data, rng, speak)

        await self.action("start", "gomoku")
        with patch.object(game, "ai_turn", side_effect=slow_ai):
            await self.action("move", json.dumps({"x": 7, "y": 7}))
            await asyncio.wait_for(started.wait(), 2)
            state, _ = await asyncio.wait_for(self.action("pause"), 2)
            self.assertEqual(state["room"]["phase"], "paused")
            self.assertEqual(state["room"]["view"]["move_count"], 1)
            release.set()
            await self.fixture.drain()
            self.assertEqual((await self.state())["room"]["view"]["move_count"], 1)
        await self.action("resume")
        state = await self.wait_for_human()
        self.assertEqual(state["room"]["view"]["move_count"], 2)

    async def test_conversation_identity_and_message_receipt_survive_new_invite(self):
        before = await self.state()
        state, body = await self.action("chat", "这句只出现一次。")
        human = [item for item in state["messages"] if item.get("request_id") == body["id"]]
        self.assertEqual(len(human), 1)
        url = await self.plugin.room_link(self.fixture.event("/play"))
        refreshed = await self.login(self.client, url)
        self.assertEqual(refreshed["conversation_id"], before["conversation_id"])
        self.assertEqual(refreshed["messages"], state["messages"])

    async def test_pause_uses_latest_revision_of_same_game_after_ai_reply(self):
        await self.action("start", "gomoku")
        after_move, _ = await self.action("move", json.dumps({"x": 7, "y": 7}))
        room = after_move["room"]
        await self.wait_for_human()
        paused, _ = await self.action("pause", body={"id": uuid.uuid4().hex, "action": "pause",
                                                   "room_id": room["id"], "revision": room["revision"]})
        self.assertEqual(paused["room"]["phase"], "paused")
        self.assertEqual(paused["room"]["view"]["move_count"], 2)

    async def test_chat_can_finish_while_ai_is_thinking_without_losing_messages(self):
        from unittest.mock import patch
        started, release = asyncio.Event(), asyncio.Event()
        game = GAMES["gomoku"]
        original = game.ai_turn
        async def slow(data, rng, speak):
            started.set()
            await release.wait()
            return await original(data, rng, speak)
        await self.action("start", "gomoku")
        with patch.object(game, "ai_turn", side_effect=slow):
            await self.action("move", json.dumps({"x": 7, "y": 7}))
            await asyncio.wait_for(started.wait(), 2)
            chatted, _ = await asyncio.wait_for(self.action("chat", "慢慢来，我陪着你。"), 2)
            self.assertEqual(chatted["room"]["view"]["move_count"], 1)
            self.assertTrue(any(message["text"] == "慢慢来，我陪着你。" for message in chatted["messages"]))
            release.set()
            state = await self.wait_for_human()
        self.assertEqual(state["room"]["view"]["move_count"], 2)
        self.assertTrue(any(message["text"] == "慢慢来，我陪着你。" for message in state["room"]["messages"]))
        self.assertTrue(any(message["text"] == "慢慢来，我陪着你。" for message in state["messages"]))

    async def test_ai_comment_never_blocks_next_move_and_is_discarded_after_switch(self):
        from unittest.mock import patch
        from astrbot_plugin_play_together.prompts import BOARD_SPEECH_SYSTEM
        entered, release = asyncio.Event(), asyncio.Event()
        async def generate(view, system, data):
            if system == BOARD_SPEECH_SYSTEM:
                entered.set()
                await release.wait()
                return "这句旧局的话不能串过去。"
            return ""
        self.plugin.runtime.generate.side_effect = generate
        await self.action("start", "gomoku")
        self.plugin.config["model_voice"] = True
        await self.action("move", json.dumps({"x": 7, "y": 7}))
        state = await self.wait_for_human()
        await asyncio.wait_for(entered.wait(), 2)
        self.assertFalse(state["busy"])
        switched, _ = await asyncio.wait_for(self.action("switch", "coin_cast"), 2)
        release.set()
        await asyncio.sleep(.03)
        self.assertNotIn("不能串过去", json.dumps(await self.state(), ensure_ascii=False))
        self.assertEqual(switched["room"]["game"], "coin_cast")

    async def test_ai_comment_arrives_as_speech_after_legal_move(self):
        from astrbot_plugin_play_together.prompts import BOARD_SPEECH_SYSTEM
        async def generate(view, system, data):
            if system == BOARD_SPEECH_SYSTEM:
                return "这步我可要认真接住，别小看我。"
            return ""
        self.plugin.runtime.generate.side_effect = generate
        await self.action("start", "gomoku")
        self.plugin.config["model_voice"] = True
        await self.action("move", json.dumps({"x": 7, "y": 7}))
        await self.wait_for_human()
        tasks = list(self.plugin.speeches.values())
        if tasks:
            await asyncio.wait_for(asyncio.gather(*tasks), 2)
        state = await self.state()
        self.assertEqual(state["room"]["view"]["move_count"], 2)
        self.assertTrue(any(message["kind"] == "speech" and "别小看我" in message["text"] for message in state["messages"]))

    async def test_chat_stays_continuous_if_game_finishes_while_model_replies(self):
        from astrbot_plugin_play_together.prompts import WEB_CHAT_SYSTEM
        entered, release = asyncio.Event(), asyncio.Event()
        async def generate(view, system, data):
            if system == WEB_CHAT_SYSTEM:
                entered.set()
                await release.wait()
                return "这局结束也没关系，我们接着聊。"
            return ""
        self.plugin.runtime.generate.side_effect = generate
        await self.action("start", "number")
        chat = asyncio.create_task(self.action("chat", "下完我们也聊一会儿吧。"))
        await asyncio.wait_for(entered.wait(), 2)
        await self.action("concede")
        release.set()
        state, _ = await asyncio.wait_for(chat, 2)
        self.assertIsNone(state["room"])
        self.assertTrue(any("接着聊" in message["text"] for message in state["messages"]))

    async def test_board_selection_reuses_its_line_without_second_model_request(self):
        await self.action("start", "gomoku")
        self.plugin.config["model_voice"] = True
        self.plugin.runtime.generate.reset_mock()
        async def generate(view, system, data):
            if "choices" in data:
                return json.dumps({"action": data["choices"][0]["id"], "line": "你的中路我可盯上了。"}, ensure_ascii=False)
            self.fail("A valid selection line must not trigger a second commentary request")
        self.plugin.runtime.generate.side_effect = generate
        await self.action("move", json.dumps({"x": 7, "y": 7}))
        await self.wait_for_human()
        self.plugin.runtime.generate.assert_awaited_once()
        state = await self.state()
        self.assertTrue(any(item["kind"] == "speech" and "中路" in item["text"] for item in state["messages"]))

    async def test_local_chess_mode_does_not_spend_model_calls_but_chat_still_works(self):
        await self.action("start", "gomoku")
        self.plugin.runtime.generate.reset_mock()
        await self.action("move", json.dumps({"x": 7, "y": 7}))
        await self.wait_for_human()
        self.plugin.runtime.generate.assert_not_awaited()
        await self.action("chat", "这一局我们慢慢来")
        self.plugin.runtime.generate.assert_awaited_once()

    async def test_direct_chat_cancels_old_aside_and_avoids_immediate_extra_comment(self):
        from astrbot_plugin_play_together.prompts import BOARD_SPEECH_SYSTEM
        entered = asyncio.Event()
        async def generate(view, system, data):
            if system == BOARD_SPEECH_SYSTEM:
                entered.set()
                await asyncio.Event().wait()
            return "先接住你刚才说的话。"
        await self.action("start", "gomoku")
        self.plugin.config["model_voice"] = True
        self.plugin.runtime.generate.side_effect = generate
        room = self.plugin.state.rooms[self.fixture.origin]
        self.plugin.schedule_speech(room, "我刚落下一子。")
        await asyncio.wait_for(entered.wait(), 2)
        old = self.plugin.speeches[self.fixture.origin]
        await self.action("chat", "先聊一会儿")
        await asyncio.sleep(0)
        self.assertTrue(old.cancelled())
        self.plugin.schedule_speech(room, "另一句旧评论")
        self.assertFalse(self.plugin.speeches)
