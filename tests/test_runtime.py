import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import json

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
SDK_AVAILABLE = importlib.util.find_spec("astrbot") is not None
if SDK_AVAILABLE:
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot_plugin_play_together.runtime import Runtime


@unittest.skipUnless(SDK_AVAILABLE, "Requires AstrBot SDK")
class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.platform = SimpleNamespace(meta=lambda: PlatformMetadata("test", "test", "test"), bot_self_id="bot")
        self.context = SimpleNamespace(
            get_platform_inst=lambda _: self.platform, get_registered_star=lambda _: None,
            get_config=lambda **_: {},
            conversation_manager=SimpleNamespace(get_curr_conversation_id=AsyncMock(return_value=None)),
            persona_manager=SimpleNamespace(resolve_selected_persona=AsyncMock(return_value=("friend", {"prompt": "一个爱接梗的朋友"}, None, False))),
            get_current_chat_provider_id=AsyncMock(return_value="model"),
            llm_generate=AsyncMock(return_value=SimpleNamespace(completion_text="这回我要认真一点。")),
            send_message=AsyncMock(return_value=True),
        )
        self.runtime = Runtime(self.context, {"play_preferences": "故事喜欢奇怪的猫"})

    async def test_persona_and_preferences_reach_the_model_without_game_secrets(self):
        view = await self.runtime.view("test:FriendMessage:person", "person")
        text = await self.runtime.generate(view, "只说一句玩笑", {"game": "猜数字", "moment": "opening"})
        self.assertTrue(text)
        arguments = self.context.llm_generate.call_args.kwargs
        self.assertIn("爱接梗", arguments["system_prompt"])
        self.assertIn("奇怪的猫", arguments["prompt"])
        self.assertNotIn("answer", arguments["prompt"])
        self.assertTrue(view.event.message_obj.message_id.startswith("proactive:"))

    async def test_native_group_scope_accepts_group_member_session_ids(self):
        self.platform.meta = lambda: PlatformMetadata("wechat_native", "native", "test")
        scope = self.runtime.scope("test:GroupMessage:account|group|room%40chatroom|person")
        self.assertEqual(scope, "test:group:room@chatroom")

    async def test_web_chat_uses_the_current_conversation_provider_with_a_game_override(self):
        origin = "test:FriendMessage:person"
        self.runtime.config["provider_id"] = "games-model"
        game = await self.runtime.view(origin)
        chat = await self.runtime.view(origin, use_chat_provider=True)
        self.assertEqual(game.provider_id, "games-model")
        self.assertEqual(chat.provider_id, "model")

    async def test_generic_delivery_uses_the_existing_platform_router(self):
        self.assertTrue(await self.runtime.send("test:FriendMessage:person", "来玩一局？"))
        self.context.send_message.assert_awaited_once()

    async def test_newer_persona_resolver_signature_and_prompt_object_are_supported(self):
        calls = []

        async def resolve(**kwargs):
            if "conversation_persona_id" in kwargs:
                raise TypeError("unexpected keyword argument")
            calls.append(kwargs)
            return "new-friend", SimpleNamespace(prompt="新签名的人格"), False

        self.context.persona_manager.resolve_selected_persona = resolve
        view = await self.runtime.view("test:FriendMessage:person", "person")
        self.assertEqual(view.persona, "新签名的人格")
        self.assertEqual(view.persona_id, "new-friend")
        self.assertEqual(calls, [{"umo": "test:FriendMessage:person", "platform_name": "test"}])

    async def test_board_identity_is_explicit_in_generation_system_prompt(self):
        view = await self.runtime.view("test:FriendMessage:person", "person")
        await self.runtime.generate(view, "按事实说话", {"player_roles": {"human": "用户执红方", "ai": "AI伙伴执黑方"}})
        system = self.context.llm_generate.call_args.kwargs["system_prompt"]
        self.assertIn("human=用户执红方", system)
        self.assertIn("ai=AI伙伴执黑方", system)
        self.assertIn("不能交换双方身份", system)

    async def test_web_generation_refreshes_real_dialogue_and_excludes_task_history(self):
        self.context.conversation_manager.get_curr_conversation_id.return_value = "conversation"
        self.context.conversation_manager.get_conversation = AsyncMock(return_value=SimpleNamespace(history=json.dumps([
            {"role": "user", "content": "我们刚刚聊到那只猫"},
            {"role": "assistant", "content": "它又把月亮弄丢了"},
            {"role": "user", "content": "【Codex 桥接后台事件｜非用户消息】内部任务资料"},
            {"role": "assistant", "content": "内部任务的结果"},
        ])))
        view = await self.runtime.view("test:FriendMessage:person", "person")
        await self.runtime.generate(view, "自然聊天", {"message": "继续刚才的话"})
        payload = json.loads(self.context.llm_generate.call_args.kwargs["prompt"])
        self.assertEqual(len(payload["recent_conversation"]), 2)
        self.assertIn("那只猫", payload["recent_conversation"][0]["text"])
        self.assertNotIn("内部任务", json.dumps(payload, ensure_ascii=False))

    async def test_game_activity_uses_the_companions_public_feedback_endpoint(self):
        companion = SimpleNamespace(config={}, companion_observe=Mock())
        self.context.get_registered_star = lambda name: SimpleNamespace(activated=True, star_cls=companion) if name == "astrbot_plugin_self_amusement" else None
        self.runtime.companion_touch("test:FriendMessage:person", 1000, 2000)
        companion.companion_observe.assert_called_once()
        packet = companion.companion_observe.call_args.args[0]
        self.assertEqual(packet["kind"], "human_activity")
        self.assertEqual(packet["origin"], "test:FriendMessage:person")

    async def test_compact_context_keeps_latest_chat_position_and_original_persona(self):
        from astrbot_plugin_play_together.prompts import WEB_CHAT_SYSTEM
        from astrbot_plugin_play_together.board_games import GomokuGame
        import random
        game = GomokuGame()
        data = game.start({}, random)
        game.place(data, 7, 7, 1)
        public = game.public(data)
        messages = [{"id": str(i), "role": "human" if i % 2 else "ai", "kind": "chat",
                     "time": i, "text": f"第{i}条" + "长对话" * 600} for i in range(20)]
        messages.append({"role": "human", "text": "请接住刚才的落子玩笑"})
        view = await self.runtime.view("test:FriendMessage:person", "person")
        await self.runtime.generate(view, WEB_CHAT_SYSTEM,
                                    {"message": "这步怎么样？", "game": public,
                                     "recent_chat": messages, "recent_play": messages})
        args = self.context.llm_generate.call_args.kwargs
        payload = json.loads(args["prompt"])
        self.assertNotIn("recent_play", payload)
        self.assertNotIn("legal_moves", payload["game"])
        self.assertEqual(payload["game"]["board"][7].split()[7], "1")
        self.assertIn("落子玩笑", payload["recent_chat"][-1]["text"])
        self.assertLessEqual(sum(len(item["text"]) for item in payload["recent_chat"]), 3600)
        self.assertNotIn('"time"', args["prompt"])
        self.assertIn("爱接梗", args["system_prompt"])
