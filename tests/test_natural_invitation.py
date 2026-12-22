"""Natural speech remains regular dialogue, with an actionable invitation tool."""
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
SDK = importlib.util.find_spec("astrbot") is not None
if SDK:
    import test_plugin as fixtures
    from astrbot.api.provider import ProviderRequest, LLMResponse
    from astrbot.core.agent.tool import FunctionTool, ToolSet


@unittest.skipUnless(SDK, "Requires AstrBot SDK")
class NaturalInvitationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = fixtures.PluginTests()
        await self.fixture.asyncSetUp()
        self.addAsyncCleanup(self.fixture.asyncTearDown)
        self.plugin = self.fixture.plugin
        self.tool = FunctionTool(name="play_together_turn", description="自然邀玩时获取网页入口或配置状态",
            parameters={"type": "object", "properties": {"action": {"type": "string"}, "value": {"type": "string"}}})
        self.fixture.context.get_llm_tool_manager = lambda: SimpleNamespace(get_func=lambda _: self.tool)

    async def test_actual_failed_wechat_phrases_get_real_status_without_commands(self):
        for text in ("来啊来啊，试试我们下午做的小游戏", "来啊五子棋", "来啊五子棋，刚才没选上", "直接和你说，玩五子棋，也可以吧", "陪我下棋"):
            with self.subTest(text=text):
                event = self.fixture.event(text)
                request = ProviderRequest(prompt=text, system_prompt="原人格")
                await self.plugin.normal_request(event, request)
                self.assertIn(self.tool, request.func_tool.tools)
                hint = "\n".join(part.text for part in request.extra_user_content_parts)
                self.assertIn('"ready": false', hint)
                self.assertIn("web_enabled", hint)
                self.assertIn("不要求再输入 /play", hint)
                self.assertFalse(event.is_stopped())
                self.assertEqual(request.prompt, text)
                self.assertEqual(request.system_prompt, "原人格")
                self.assertFalse(self.plugin.state.rooms)
        result = await self.plugin.model_turn(self.fixture.event("来啊五子棋"), "web", "五子棋")
        self.assertIn("web_enabled", result)
        self.assertNotIn("没勾选", result)

    async def test_followup_acceptance_and_paraphrase_can_use_the_capability(self):
        request = ProviderRequest(prompt="好啊，来吧", contexts=[{"role": "assistant", "content": "要一起下五子棋吗？"}])
        await self.plugin.normal_request(self.fixture.event("好啊，来吧"), request)
        self.assertIn(self.tool, request.func_tool.tools)
        self.assertTrue(request.extra_user_content_parts)
        request = ProviderRequest(prompt="就这个，开吧")
        await self.plugin.normal_request(self.fixture.event("就这个，开吧"), request)
        self.assertIn(self.tool, request.func_tool.tools)  # semantics belong to the conversation model
        self.assertFalse(request.extra_user_content_parts)

    async def test_ordinary_chat_keeps_other_tools_without_game_rules(self):
        other = FunctionTool(name="calculate", description="计算", parameters={"type": "object", "properties": {}})
        contexts = [{"role": "assistant", "content": "明天早点出门？"}]
        request = ProviderRequest(prompt="好啊来吧", system_prompt="原人格", contexts=contexts, func_tool=ToolSet([other]))
        await self.plugin.normal_request(self.fixture.event(request.prompt), request)
        self.assertIn(other, request.func_tool.tools)
        self.assertEqual(request.contexts, contexts)
        self.assertEqual(request.system_prompt, "原人格")
        self.assertFalse(request.extra_user_content_parts)
        self.assertFalse(self.fixture.messages)

    async def test_all_unavailable_states_are_reported_truthfully(self):
        self.plugin.config["web_enabled"] = True
        state = self.plugin.web.availability()
        self.assertIn("web_public_url", state["reason"])
        self.plugin.web.error = "OSError"
        self.assertIn("启动失败", self.plugin.web.availability()["reason"])
        self.plugin.web.error = ""
        self.plugin.web.base_url = "http://127.0.0.1:8765"
        self.assertIn("尚未启动", self.plugin.web.availability()["reason"])

    async def test_real_agent_loop_returns_link_for_natural_wechat_request(self):
        from astrbot.core.agent.hooks import BaseAgentRunHooks
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
        from mcp.types import CallToolResult, TextContent
        self.plugin.config.update(web_enabled=True, web_port=0, web_public_url="http://127.0.0.1:8765")
        await self.plugin.web.start()
        self.assertTrue(self.plugin.web.available)
        event = self.fixture.event("来啊五子棋")
        request = ProviderRequest(prompt=event.get_message_str(), system_prompt="原人格")
        await self.plugin.normal_request(event, request)
        results = []
        plugin = self.plugin

        class Executor:
            async def execute(self, tool, run_context, **kwargs):
                result = await plugin.model_turn(run_context.context.event, **kwargs)
                results.append(result)
                yield CallToolResult(content=[TextContent(type="text", text=result)])

        async def respond(**kwargs):
            if not results:
                self.assertIn(self.tool, kwargs["func_tool"].tools)
                return LLMResponse(role="assistant", completion_text="", tools_call_name=[self.tool.name],
                    tools_call_args=[{"action": "web", "value": "gomoku"}], tools_call_ids=["invite-natural"])
            return LLMResponse(role="assistant", completion_text="来吧，小屋等你。\n" + results[-1].splitlines()[-1])

        provider = SimpleNamespace(provider_config={"id": "natural-test", "max_context_tokens": 0},
                                   get_model=lambda: "natural-test-model", text_chat=AsyncMock(side_effect=respond))
        runner = ToolLoopAgentRunner()
        await runner.reset(provider=provider, request=request, run_context=ContextWrapper(context=SimpleNamespace(event=event)),
                           tool_executor=Executor(), agent_hooks=BaseAgentRunHooks(), streaming=False)
        async with __import__("asyncio").timeout(5):
            async for _ in runner.step():
                pass
        self.assertTrue(results)
        self.assertIn("http://127.0.0.1:8765/#", results[-1])
        self.assertEqual(list(self.plugin.state.accesses.values())[-1].game, "gomoku")
        self.assertFalse(self.plugin.state.rooms)
        self.assertFalse(event.is_stopped())
        self.assertFalse(self.fixture.messages)
