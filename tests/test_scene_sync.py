"""Committed webpage moves must reach ordinary conversation, without keyword gating."""
import importlib.util
import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
SDK = importlib.util.find_spec("astrbot") is not None
if SDK:
    import test_plugin as fixtures
    from astrbot.api.provider import ProviderRequest
    from astrbot_plugin_play_together.framework import committed_scene
    from astrbot_plugin_play_together.state import Target


@unittest.skipUnless(SDK, "Requires AstrBot SDK")
class SceneSyncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = fixtures.PluginTests()
        await self.fixture.asyncSetUp()
        self.addAsyncCleanup(self.fixture.asyncTearDown)
        self.plugin = self.fixture.plugin
        # Shape of the observed pre-upgrade save: no recent_moves field.
        self.finished = {"game": "gomoku", "phase": "finished", "outcome": "bot_won", "updated": time.time(),
                         "view": {"move_count": 20, "last_move": {"x": 3, "y": 10, "color": 2}, "next": "finished"}}
        self.plugin.state.targets[self.fixture.origin] = Target(last_game="gomoku", last_player="person",
            last_result="白方获胜", last_room=self.finished)

    def scene_parts(self, request):
        return [part.text for part in request.extra_user_content_parts
                if part.text.startswith("<play_together_committed_scene>")]

    async def test_actual_keyword_free_followup_gets_finished_board_despite_old_empty_claim(self):
        self.plugin.config["interop_enabled"] = False
        text = "点错了"
        contexts = [{"role": "assistant", "content": "棋盘干干净净的，一颗子都没有。"}]
        request = ProviderRequest(prompt=text, system_prompt="原人格", contexts=contexts)
        await self.plugin.normal_request(self.fixture.event(text), request)
        parts = self.scene_parts(request)
        self.assertEqual(len(parts), 1)
        self.assertIn('"move_count":20', parts[0])
        self.assertIn('"outcome":"bot_won"', parts[0])
        self.assertIn('"actor":"ai"', parts[0])
        self.assertIn('"to":"D11"', parts[0])
        self.assertEqual(request.prompt, text)
        self.assertEqual(request.system_prompt, "原人格")
        self.assertEqual(request.contexts, contexts)
        self.assertFalse(self.fixture.messages)

    async def test_scene_is_refreshed_once_per_tool_loop_and_does_not_leak_to_other_player(self):
        request = ProviderRequest(prompt="哦？")
        event = self.fixture.event("哦？")
        await self.plugin.normal_request(event, request)
        self.finished["view"]["move_count"] = 22
        await self.plugin.normal_request(event, request)
        parts = self.scene_parts(request)
        self.assertEqual(len(parts), 1)
        self.assertIn('"move_count":22', parts[0])
        other = ProviderRequest(prompt="哦？")
        await self.plugin.normal_request(self.fixture.event("哦？", user="another"), other)
        self.assertFalse(self.scene_parts(other))

    async def test_old_finished_game_does_not_attach_to_unrelated_new_topic(self):
        self.finished["updated"] = time.time() - 3600
        request = ProviderRequest(prompt="今天吃什么？")
        await self.plugin.normal_request(self.fixture.event(request.prompt), request)
        self.assertFalse(self.scene_parts(request))

    async def test_web_chat_after_finish_knows_local_ai_move_and_actual_winner(self):
        await self.plugin.process_chat(self.fixture.origin, {"origin": self.fixture.origin, "sender": "person",
            "label": "朋友", "text": "你刚才赢了吗？", "id": "scene-chat", "kind": "chat"})
        data = self.plugin.runtime.generate.call_args.args[2]
        self.assertEqual(data["play_scene"]["outcome"], "bot_won")
        self.assertEqual(data["play_scene"]["recent_moves"][-1], {"actor": "ai", "piece": "白子", "to": "D11"})

    async def test_active_scene_has_both_players_real_moves(self):
        room = await self.fixture.start("gomoku")
        room.data["board"][7][7], room.data["board"][6][7] = 1, 2
        room.data["moves"] = [{"x": 7, "y": 7, "color": 1}, {"x": 7, "y": 6, "color": 2}]
        scene = self.plugin.conversation_scene(self.fixture.event("这步啊？"))
        self.assertEqual(scene["move_count"], 2)
        self.assertEqual([item["actor"] for item in scene["recent_moves"]], ["human", "ai"])
        self.assertEqual(scene["recent_moves"][-1]["to"], "H7")

    async def test_main_conversation_gets_only_the_current_players_recent_web_dialogue(self):
        self.plugin.config["interop_enabled"] = False
        event = self.fixture.event("那就这么叫吧", group="group")
        origin = event.unified_msg_origin
        scope = self.plugin.runtime.event_scope(event)
        await self.plugin.process_chat(scope, {"origin": origin, "sender": "person", "label": "朋友",
            "text": "把这个故事叫护城河吧", "id": "voice-one", "kind": "chat", "voice": True})
        history = self.plugin.dialogue(origin, "person")
        history.insert(0, {"time": time.time() - 3600, "kind": "chat", "role": "human", "text": "上次的旧话"})
        request = ProviderRequest(prompt=event.get_message_str(), system_prompt="原人格")
        for _ in range(2):
            await self.plugin.normal_request(event, request)
        parts = [p for p in request.extra_user_content_parts if p.text.startswith("<play_together_recent_dialogue>")]
        self.assertEqual(len(parts), 1)
        self.assertIn("把这个故事叫护城河吧", parts[0].text)
        self.assertIn("门自己变成了一只小鸭子", parts[0].text)
        self.assertNotIn("上次的旧话", parts[0].text)
        self.assertTrue(parts[0]._no_save)
        self.assertEqual(request.prompt, "那就这么叫吧")
        self.assertEqual(request.system_prompt, "原人格")
        other = ProviderRequest(prompt="叫什么？")
        await self.plugin.normal_request(self.fixture.event("叫什么？", user="another", group="group"), other)
        self.assertFalse(any(p.text.startswith("<play_together_recent_dialogue>") for p in other.extra_user_content_parts))
